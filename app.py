"""
Audio -> LRC  (local app for low-end PCs)

Run from source:  python app.py
Or use the packaged AudioToLRC.exe (see README).

1. Pick a small Whisper model and download it (one time, stored in ./models)
2. Choose a song
3. Wait -> the .lrc is saved to ./output
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, Response, jsonify, request

FROZEN = getattr(sys, "frozen", False)  # True inside the PyInstaller .exe
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).parent.resolve()
MODELS_DIR = BASE / "models"
OUT_DIR = BASE / "output"
MODELS_DIR.mkdir(exist_ok=True)
OUT_DIR.mkdir(exist_ok=True)

if FROZEN:  # no console in the exe: send messages to a log file instead
    try:
        _log = open(BASE / "app.log", "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = _log
    except Exception:
        pass

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB upload limit
NATIVE = False  # set True when running inside the desktop window

# ---------------------------------------------------------------- models ----
# Only small models (all under ~500 MB) so they suit low-budget PCs.
MODELS = {
    "tiny": dict(repo="Systran/faster-whisper-tiny", size_mb=75, speed=5, accuracy=1,
                 note="Lightest and fastest. Rough results on songs; good for a quick test."),
    "base": dict(repo="Systran/faster-whisper-base", size_mb=145, speed=4, accuracy=2,
                 note="Good starting point for weak PCs. Multi-language."),
    "base.en": dict(repo="Systran/faster-whisper-base.en", size_mb=145, speed=4, accuracy=3,
                    note="Same size as base but better for ENGLISH songs only."),
    "small": dict(repo="Systran/faster-whisper-small", size_mb=480, speed=3, accuracy=3,
                  note="Best quality in this list. Multi-language. Slower and warmer."),
    "small.en": dict(repo="Systran/faster-whisper-small.en", size_mb=480, speed=3, accuracy=4,
                     note="Best quality for ENGLISH songs only. Slower and warmer."),
}

CORES = os.cpu_count() or 2
RECOMMENDED = "base" if CORES <= 4 else "small"


def lower_priority():
    """Run below normal priority so the PC stays responsive and cooler."""
    try:
        if sys.platform == "win32":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000)  # BELOW_NORMAL
        else:
            os.nice(10)
    except Exception:
        pass


def model_dir(name):
    return MODELS_DIR / name


def is_downloaded(name):
    return (model_dir(name) / ".complete").exists()


def dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


downloads = {}  # name -> {"state", "total", "error"}


def download_worker(name):
    info = downloads[name]
    repo = MODELS[name]["repo"]
    try:
        from huggingface_hub import HfApi, snapshot_download
        try:  # exact total size so the progress bar is accurate
            meta = HfApi().model_info(repo, files_metadata=True)
            total = sum((s.size or 0) for s in meta.siblings)
            if total:
                info["total"] = total
        except Exception:
            pass
        snapshot_download(repo_id=repo, local_dir=str(model_dir(name)))
        (model_dir(name) / ".complete").write_text("ok")
        info["state"] = "done"
    except Exception as e:
        info["state"] = "error"
        info["error"] = str(e)[:300]


_loaded = {}
_load_lock = threading.Lock()


def get_model(name, threads):
    key = (name, threads)
    with _load_lock:
        if key not in _loaded:
            from faster_whisper import WhisperModel
            _loaded.clear()  # keep only one model in memory
            _loaded[key] = WhisperModel(str(model_dir(name)), device="cpu",
                                        compute_type="int8", cpu_threads=threads,
                                        num_workers=1)
        return _loaded[key]


@app.get("/api/status")
def status():
    out = []
    for name, m in MODELS.items():
        d = downloads.get(name)
        downloading = bool(d and d["state"] == "downloading")
        percent = 0.0
        if downloading:
            percent = min(99.0, dir_size(model_dir(name)) / max(d["total"], 1) * 100)
        out.append(dict(
            name=name, size_mb=m["size_mb"], speed=m["speed"], accuracy=m["accuracy"],
            note=m["note"], downloaded=is_downloaded(name), downloading=downloading,
            percent=percent,
            error=d["error"] if d and d["state"] == "error" else None,
        ))
    return jsonify(cores=CORES, recommended=RECOMMENDED, native=NATIVE, models=out)


@app.post("/api/download/<name>")
def download(name):
    if name not in MODELS:
        return jsonify(error="Unknown model"), 404
    if is_downloaded(name) or (downloads.get(name) or {}).get("state") == "downloading":
        return jsonify(ok=True)
    downloads[name] = dict(state="downloading", total=MODELS[name]["size_mb"] * 1_000_000,
                           error=None)
    threading.Thread(target=download_worker, args=(name,), daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/delete/<name>")
def delete(name):
    if name not in MODELS:
        return jsonify(error="Unknown model"), 404
    _loaded.clear()
    shutil.rmtree(model_dir(name), ignore_errors=True)
    downloads.pop(name, None)
    return jsonify(ok=True)


# ----------------------------------------------------------- transcription --
jobs = {}
_run_lock = threading.Lock()  # one transcription at a time


def fmt(t):
    t = max(0.0, t)
    m = int(t // 60)
    s = t - m * 60
    if round(s, 2) >= 60:  # avoid "00:60.00"
        m, s = m + 1, 0.0
    return f"{m:02d}:{s:05.2f}"


def safe_name(title):
    return re.sub(r'[\\/:*?"<>|]', "_", title).strip() or "lyrics"


def transcribe_worker(jid, path, filename, opts):
    job = jobs[jid]
    try:
        with _run_lock:
            job["state"] = "loading"
            gentle = opts["gentle"]
            threads = max(1, CORES // 2) if gentle else CORES
            model = get_model(opts["model"], threads)
            job["state"] = "running"
            job["t0"] = time.time()
            segments, info = model.transcribe(
                path, language=opts["lang"], vad_filter=opts["vad"],
                beam_size=1 if gentle else 5,          # greedy search = much less CPU
                word_timestamps=opts["word"],
                condition_on_previous_text=False,       # avoids repeated-line loops in songs
            )
            dur = info.duration or 0
            lines = []
            last = time.time()
            for seg in segments:
                text = seg.text.strip()
                if dur:
                    job["progress"] = min(99.0, seg.end / dur * 100)
                if text:
                    if opts["word"] and seg.words:
                        # Enhanced LRC: [line start]<word start>word <word start>word <end>
                        parts = [f"<{fmt(w.start)}>{w.word.strip()}"
                                 for w in seg.words if w.word.strip()]
                        lines.append(f"[{fmt(seg.start)}]" + " ".join(parts)
                                     + f" <{fmt(seg.words[-1].end)}>")
                    else:
                        lines.append(f"[{fmt(seg.start)}]{text}")
                if gentle:  # brief rest after each chunk so the CPU can cool down
                    time.sleep(min(3.0, (time.time() - last) * 0.3))
                last = time.time()
            title = Path(filename).stem or "lyrics"
            header = [f"[ti:{title}]", f"[length:{fmt(dur)[:5]}]", "[by:audio-to-lrc]"]
            lrc = "\n".join(header + lines)
            name = safe_name(title)
            out_path = OUT_DIR / f"{name}.lrc"
            out_path.write_text(lrc, encoding="utf-8")
            job.update(lrc=lrc, name=name, language=info.language,
                       saved_to=str(out_path), progress=100.0, state="done")
    except Exception as e:
        job.update(state="error", error=str(e)[:400])
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


@app.post("/api/transcribe")
def transcribe():
    f = request.files.get("audio")
    model = request.form.get("model", "")
    if not f:
        return jsonify(error="No file uploaded"), 400
    if model not in MODELS or not is_downloaded(model):
        return jsonify(error="Download the selected model first."), 400
    suffix = os.path.splitext(f.filename or "")[1] or ".mp3"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        f.save(tmp.name)
        path = tmp.name
    lang = request.form.get("language", "").strip() or None
    if model.endswith(".en"):
        lang = "en"  # English-only models
    opts = dict(
        model=model, lang=lang,
        vad=request.form.get("vad") == "on",
        word=request.form.get("mode") == "word",
        gentle=request.form.get("gentle") == "on",
    )
    jid = uuid.uuid4().hex
    jobs[jid] = dict(state="queued", progress=0.0, t0=time.time())
    threading.Thread(target=transcribe_worker, args=(jid, path, f.filename or "", opts),
                     daemon=True).start()
    return jsonify(job=jid)


@app.get("/api/job/<jid>")
def job_status(jid):
    j = jobs.get(jid)
    if not j:
        return jsonify(error="Unknown job"), 404
    out = {k: v for k, v in j.items() if k != "t0"}
    out["elapsed"] = time.time() - j["t0"]
    return jsonify(out)


@app.post("/api/save")
def save():
    d = request.get_json(silent=True) or {}
    path = OUT_DIR / f"{safe_name(str(d.get('name', 'lyrics')))}.lrc"
    path.write_text(str(d.get("text", "")), encoding="utf-8")
    return jsonify(path=str(path))


@app.post("/api/open-output")
def open_output():
    try:
        if sys.platform == "win32":
            os.startfile(OUT_DIR)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(OUT_DIR)])
        else:
            subprocess.Popen(["xdg-open", str(OUT_DIR)])
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(ok=True)


# ------------------------------------------------------------------- page ---
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Audio to LRC</title>
<style>
 :root{--bg:#fafaf8;--fg:#1c1c1a;--mut:#6b6b66;--card:#fff;--bd:#e2e2dc;--ac:#4f46e5;--ok:#15803d;--err:#b91c1c}
 @media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#eeeeea;--mut:#9a9a93;--card:#202020;--bd:#33332f;--ac:#818cf8;--ok:#4ade80;--err:#f87171}}
 *{box-sizing:border-box} [hidden]{display:none!important}
 body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif}
 main{max-width:780px;margin:0 auto;padding:28px 20px 80px}
 h1{font-size:26px;margin:0 0 4px} h2{font-size:18px;margin:30px 0 8px} p.sub{color:var(--mut);margin:0}
 small,.hint{color:var(--mut);font-size:13px}
 .card{display:flex;gap:16px;justify-content:space-between;align-items:center;border:2px solid var(--bd);border-radius:12px;padding:12px 14px;margin:8px 0;background:var(--card)}
 .card:not(.off){cursor:pointer} .card.sel{border-color:var(--ac)}
 .meta{font-size:13px;letter-spacing:1px;margin:2px 0}
 .tag{background:var(--ac);color:#fff;font-size:11px;padding:2px 8px;border-radius:99px;margin-left:8px}
 .side{min-width:150px;text-align:right}
 .ok{color:var(--ok);font-weight:600} .err{color:var(--err)}
 .bar{height:8px;border-radius:99px;background:var(--bd);overflow:hidden;margin:4px 0}
 .bar i{display:block;height:100%;background:var(--ac);width:0;transition:width .4s}
 .drop{border:2px dashed var(--bd);border-radius:14px;padding:30px;text-align:center;background:var(--card);cursor:pointer}
 .drop.over{border-color:var(--ac)} .drop b{color:var(--ac)}
 .row{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0;align-items:end}
 label{font-size:13px;color:var(--mut);display:flex;flex-direction:column;gap:4px}
 label.chk{flex-direction:row;align-items:center;gap:6px}
 select,input[type=text]{padding:8px 10px;border:1px solid var(--bd);border-radius:8px;background:var(--card);color:var(--fg);font:inherit}
 button{padding:10px 18px;border:0;border-radius:8px;background:var(--ac);color:#fff;font:inherit;cursor:pointer}
 button:disabled{opacity:.45;cursor:not-allowed} button.sec{background:transparent;color:var(--fg);border:1px solid var(--bd);padding:7px 14px}
 textarea{width:100%;height:280px;margin-top:8px;padding:12px;border:1px solid var(--bd);border-radius:10px;background:var(--card);color:var(--fg);font:14px/1.6 ui-monospace,monospace}
 #karaoke{height:200px;overflow-y:auto;margin-top:10px;padding:12px;border:1px solid var(--bd);border-radius:10px;background:var(--card);font-size:18px;line-height:1.9}
 .ln{color:var(--mut);cursor:pointer} .ln.on{color:var(--fg);font-weight:600} .w.sung{color:var(--ac)}
 a{color:var(--ac)}
</style></head><body><main>
<h1>Audio → LRC</h1>
<p class="sub">Runs entirely on your PC. Your audio never leaves your computer.</p>

<h2>1. Choose a model</h2>
<div class="hint" id="hw">Checking your PC…</div>
<div id="models"></div>
<small>All models here are under 500 MB. Downloaded models are kept in the <code>models</code> folder next to the app.</small>

<h2>2. Choose a song</h2>
<div class="drop" id="drop"><span id="dname">Drag an audio file here or <b>browse</b></span>
<input type="file" id="file" accept="audio/*,video/*" hidden></div>
<div class="row">
 <label>Timing<select id="mode">
  <option value="line">Line by line (faster)</option>
  <option value="word">Word by word (slower)</option></select></label>
 <label>Language (blank = auto)<input type="text" id="lang" placeholder="en, fr, es…" size="10"></label>
 <label class="chk"><input type="checkbox" id="gentle" checked> Gentle mode (cooler PC, takes longer)</label>
 <label class="chk"><input type="checkbox" id="vad"> Skip silence</label>
 <label class="chk" id="autolbl"><input type="checkbox" id="auto" checked> Download a copy when done</label>
</div>
<button id="go" disabled>Generate LRC</button> <small id="gohint"></small>

<div id="prog" hidden>
 <h2>3. Working…</h2>
 <div class="bar" style="height:12px"><i id="pbar"></i></div>
 <div id="ptext" class="hint"></div>
</div>

<div id="result" hidden>
 <h2>Result</h2>
 <div id="saved" class="hint"></div>
 <audio id="player" controls style="width:100%;margin-top:10px"></audio>
 <div id="karaoke"></div>
 <h3 style="margin:20px 0 0">LRC text (editable)</h3>
 <textarea id="lrc" spellcheck="false"></textarea>
 <div class="row">
  <button id="sv">Save edits to output folder</button>
  <button class="sec" id="op">Open output folder</button>
  <button class="sec" id="dl">Download .lrc</button>
  <button class="sec" id="cp">Copy</button>
 </div>
</div>
</main>
<script>
const $=id=>document.getElementById(id);
let S=null,sel=null,file=null,fname="lyrics",L=[],delArm=null;
const esc=s=>String(s).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
const dots=n=>"●".repeat(n)+"○".repeat(5-n);
const mb=n=>n+" MB";
const mmss=s=>{s=Math.round(s);return Math.floor(s/60)+":"+String(s%60).padStart(2,"0")};

async function refresh(){
 S=await (await fetch("/api/status")).json();
 if(!sel||!S.models.find(m=>m.name===sel&&m.downloaded)){
  const ready=S.models.filter(m=>m.downloaded);
  const rec=ready.find(m=>m.name===S.recommended);
  sel=(rec||ready[0]||{}).name||null;
 }
 render();
 if(S.models.some(m=>m.downloading))setTimeout(refresh,1000);
}
function render(){
 $("hw").innerHTML="Your PC has <b>"+S.cores+" CPU cores</b> · recommended: <b>"+S.recommended+"</b>";
 $("autolbl").hidden=S.native;$("dl").hidden=S.native;
 $("models").innerHTML=S.models.map(m=>{
  let right;
  if(m.downloading)right=`<div class="bar"><i style="width:${m.percent}%"></i></div><small>Downloading… ${m.percent.toFixed(0)}%</small>`;
  else if(m.downloaded)right=`<span class="ok">✓ Ready</span><br><small><a href="#" data-del="${m.name}">remove</a></small>`;
  else right=`<button class="sec" data-dl="${m.name}">Download</button>`+(m.error?`<br><small class="err">${esc(m.error)}</small>`:"");
  return `<div class="card ${m.name===sel?"sel":""} ${m.downloaded?"":"off"}" data-pick="${m.name}">
   <div><b>${m.name}</b>${m.name===S.recommended?'<span class="tag">Recommended</span>':""} <small>${mb(m.size_mb)} download</small>
   <div class="meta">Speed ${dots(m.speed)} &nbsp; Quality ${dots(m.accuracy)}</div><small>${esc(m.note)}</small></div>
   <div class="side">${right}</div></div>`}).join("");
 updateGo();
}
$("models").onclick=async e=>{
 const dl=e.target.closest("[data-dl]"),del=e.target.closest("[data-del]"),pick=e.target.closest("[data-pick]");
 if(dl){await fetch("/api/download/"+dl.dataset.dl,{method:"POST"});refresh();return}
 if(del){
  e.preventDefault();
  if(delArm===del.dataset.del){delArm=null;await fetch("/api/delete/"+del.dataset.del,{method:"POST"});refresh()}
  else{delArm=del.dataset.del;del.textContent="click again to confirm";setTimeout(()=>{delArm=null;if(S)render()},3000)}
  return;
 }
 if(pick){const m=S.models.find(x=>x.name===pick.dataset.pick);if(m.downloaded){sel=m.name;render()}}
};
function updateGo(){
 $("go").disabled=!(file&&sel);
 $("gohint").textContent=!sel?"Download a model first.":!file?"Choose an audio file.":"";
}
function setFile(f){file=f;$("dname").textContent=f.name;updateGo()}
$("drop").onclick=()=>$("file").click();
$("file").onchange=e=>e.target.files[0]&&setFile(e.target.files[0]);
["dragover","dragenter"].forEach(ev=>$("drop").addEventListener(ev,e=>{e.preventDefault();$("drop").classList.add("over")}));
["dragleave","drop"].forEach(ev=>$("drop").addEventListener(ev,e=>{e.preventDefault();$("drop").classList.remove("over")}));
$("drop").addEventListener("drop",e=>e.dataTransfer.files[0]&&setFile(e.dataTransfer.files[0]));

function setBar(p,t){$("pbar").style.width=p+"%";$("ptext").textContent=t}
function fail(msg){$("prog").hidden=false;setBar(0,"Error: "+msg);$("ptext").className="hint err";updateGo()}

$("go").onclick=async()=>{
 const fd=new FormData();
 fd.append("audio",file);fd.append("model",sel);fd.append("language",$("lang").value);
 fd.append("mode",$("mode").value);
 if($("vad").checked)fd.append("vad","on");
 if($("gentle").checked)fd.append("gentle","on");
 $("go").disabled=true;$("result").hidden=true;$("prog").hidden=false;$("ptext").className="hint";
 setBar(0,"Uploading…");$("player").src=URL.createObjectURL(file);
 try{
  const r=await fetch("/api/transcribe",{method:"POST",body:fd});const d=await r.json();
  if(!r.ok)return fail(d.error||"Upload failed");
  poll(d.job);
 }catch(e){fail(e.message)}
};
async function poll(id){
 let d;
 try{d=await (await fetch("/api/job/"+id)).json()}catch(e){return fail("Lost connection to the app.")}
 if(d.state==="error")return fail(d.error);
 if(d.state==="done"){
  setBar(100,"Finished in "+mmss(d.elapsed)+" · detected language: "+d.language);
  fname=d.name;$("lrc").value=d.lrc;$("result").hidden=false;
  $("saved").innerHTML="Saved automatically to: <code>"+esc(d.saved_to)+"</code>";
  buildKaraoke();updateGo();
  if(!S.native&&$("auto").checked)saveLrc();
  return;
 }
 const label=d.state==="queued"?"Waiting in queue…":d.state==="loading"?"Loading model (can take a minute)…":"Transcribing… "+Math.round(d.progress)+"%";
 setBar(d.progress,label+"  ·  elapsed "+mmss(d.elapsed));
 setTimeout(()=>poll(id),1000);
}

const sec=(m,s)=>parseInt(m)*60+parseFloat(s);
function buildKaraoke(){
 L=[];const k=$("karaoke");k.innerHTML="";
 $("lrc").value.split("\n").forEach(raw=>{
  const m=raw.match(/^\[(\d+):(\d+(?:\.\d+)?)\](.*)$/);if(!m)return;
  const t=sec(m[1],m[2]);const div=document.createElement("div");div.className="ln";
  const words=[];const re=/<(\d+):(\d+(?:\.\d+)?)>([^<]*)/g;let w;
  while((w=re.exec(m[3]))){
   const txt=w[3].trim();if(!txt)continue;
   const sp=document.createElement("span");sp.className="w";sp.textContent=txt+" ";
   div.appendChild(sp);words.push({t:sec(w[1],w[2]),el:sp});
  }
  if(!words.length)div.textContent=m[3];
  div.onclick=()=>{$("player").currentTime=t;$("player").play()};
  k.appendChild(div);L.push({t,el:div,words});
 });
}
$("lrc").addEventListener("change",buildKaraoke);
$("player").addEventListener("timeupdate",()=>{
 const now=$("player").currentTime;let cur=-1;
 L.forEach((l,i)=>{if(l.t<=now)cur=i});
 L.forEach((l,i)=>{
  l.el.classList.toggle("on",i===cur);
  l.words.forEach(w=>w.el.classList.toggle("sung",i<cur||(i===cur&&w.t<=now)));
 });
 if(cur>=0)L[cur].el.scrollIntoView({block:"nearest",behavior:"smooth"});
});
function saveLrc(){
 const a=document.createElement("a");
 a.href=URL.createObjectURL(new Blob([$("lrc").value],{type:"text/plain;charset=utf-8"}));
 a.download=fname+".lrc";a.click();
}
$("dl").onclick=saveLrc;
$("sv").onclick=async()=>{
 const r=await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:fname,text:$("lrc").value})});
 const d=await r.json();$("saved").innerHTML="Saved to: <code>"+esc(d.path)+"</code>";
};
$("op").onclick=()=>fetch("/api/open-output",{method:"POST"});
$("cp").onclick=()=>{navigator.clipboard.writeText($("lrc").value)};
refresh();
</script></body></html>"""


@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


# ------------------------------------------------------------------ launch --
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_for_server(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    global NATIVE
    lower_priority()
    port = int(os.environ.get("PORT", "0")) or free_port()
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, debug=False,
                               use_reloader=False, threaded=True),
        daemon=True).start()
    wait_for_server(port)
    url = f"http://127.0.0.1:{port}"
    try:
        import webview  # native desktop window (pywebview)
        NATIVE = True
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception:
            pass
        webview.create_window("Audio to LRC", url, width=980, height=860,
                              min_size=(640, 600))
        webview.start()
        return
    except Exception as e:
        NATIVE = False
        print("Native window unavailable, using your browser instead:", e, flush=True)
    webbrowser.open(url)
    print(f"Open {url}  (Ctrl+C to quit)", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
