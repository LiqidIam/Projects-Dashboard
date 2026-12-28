# -*- coding: utf-8 -*-
"""HQ - штаб проектов. Запуск: двойной щелчок по hq.pyw (Python 3.8+; pywebview установится сам при первом запуске)
Все настройки и токен хранятся в hq_data.json рядом с этим файлом."""
import sys, os, re, json, glob, base64, shutil, socket, threading, subprocess, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(APP_DIR, "hq_data.json")
DEFAULTS = dict(root="", github_user="", token="", show_forks=False,
                sort_by="commit", group="local", run_overrides={})
LOCK = threading.Lock()
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEWCON = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
IS_WIN = os.name == "nt"


def find_git():
    g = shutil.which("git")
    if g:
        return g
    cands = []
    la = os.environ.get("LOCALAPPDATA", "")
    if la:
        cands += sorted(glob.glob(os.path.join(la, "GitHubDesktop", "app-*", "resources", "app", "git", "cmd", "git.exe")), reverse=True)
    for pf in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if pf:
            cands.append(os.path.join(pf, "Git", "cmd", "git.exe"))
    for c in cands:
        if os.path.exists(c):
            return c
    return ""


GIT = find_git()
LAST = time.time()


def py_exe():
    e = sys.executable
    if e.lower().endswith("pythonw.exe"):
        cand = e[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            return cand
    return e


# ---------- хранилище ----------
def load():
    d = {}
    with LOCK:
        try:
            with open(DATA, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError
        except FileNotFoundError:
            d = {}
        except Exception:
            try:
                shutil.copy(DATA, DATA + ".broken")
            except Exception:
                pass
            d = {}
    out = dict(DEFAULTS)
    out.update(d)
    out["run_overrides"] = dict(out.get("run_overrides") or {})
    return out


def save(d):
    with LOCK:
        tmp = DATA + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA)


def protect_data_file():
    gi = os.path.join(APP_DIR, ".gitignore")
    if not os.path.isdir(os.path.join(APP_DIR, ".git")):
        return
    try:
        txt = open(gi, encoding="utf-8").read() if os.path.exists(gi) else ""
        have = {ln.strip() for ln in txt.splitlines()}
        need = [x for x in ("hq_data.json", "hq_data.json.*", "hq.log") if x not in have]
        if need:
            with open(gi, "a", encoding="utf-8") as f:
                f.write(("\n" if txt and not txt.endswith("\n") else "") + "\n".join(need) + "\n")
    except Exception:
        pass


# ---------- git и локальные проекты ----------
def git(p, *a):
    if not GIT:
        return ""
    try:
        r = subprocess.run([GIT, "-c", "safe.directory=*", "-C", p, *a], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=8, creationflags=NOWIN)
        return r.stdout.strip()
    except Exception:
        return ""


def norm(u):
    u = (u or "").strip()
    u = re.sub(r"^git@([^:]+):", r"https://\1/", u)
    u = re.sub(r"^ssh://git@([^/]+)/", r"https://\1/", u)
    u = re.sub(r"^https://[^@/]+@", "https://", u)
    u = re.sub(r"\.git$", "", u).rstrip("/")
    return u


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


SKIPD = {"node_modules", "venv", ".venv", "__pycache__", "site-packages", "library", "temp", "obj",
         "packages", "logs", ".git", ".idea", ".vs"}
BADEXE = ("unins", "crash", "vcredist", "setup", "installer", "update", "helper", "redist", "dxsetup")


def find_exes(p, maxdepth=3):
    res = []
    for d, dirs, fs in os.walk(p):
        dirs[:] = [x for x in dirs if x.lower() not in SKIPD and not x.startswith(".")]
        depth = 0 if d == p else os.path.relpath(d, p).count(os.sep) + 1
        if depth >= maxdepth:
            dirs[:] = []
        for f in fs:
            lf = f.lower()
            if lf.endswith(".exe") and not any(b in lf for b in BADEXE):
                res.append((depth, os.path.join(d, f)))
    res.sort()
    return res


def detect_run(p):
    try:
        ents = os.listdir(p)
    except OSError:
        return None
    files = {f.lower(): f for f in ents if os.path.isfile(os.path.join(p, f))}

    def R(kind, t, label=None):
        return dict(kind=kind, target=t, label=label or os.path.relpath(t, p))

    for n in ("start.bat", "run.bat", "play.bat", "start.cmd", "run.cmd"):
        if n in files:
            return R("file", os.path.join(p, files[n]))
    exes = find_exes(p)
    if exes and exes[0][0] == 0:
        return R("exe", exes[0][1])
    if "package.json" in files:
        try:
            sc = json.load(open(os.path.join(p, files["package.json"]), encoding="utf-8")).get("scripts", {})
        except Exception:
            sc = {}
        for s in ("start", "dev"):
            if s in sc:
                return R("npm", s, "npm run " + s)
    for n in ("main.py", "app.py", "run.py", "game.py", "__main__.py"):
        if n in files:
            return R("py", os.path.join(p, files[n]))
    if "index.html" in files:
        return R("file", os.path.join(p, files["index.html"]))
    if exes:
        return R("exe", exes[0][1])
    return None


def from_override(path):
    ext = os.path.splitext(path)[1].lower()
    kind = "exe" if ext == ".exe" else "py" if ext == ".py" else "file"
    return dict(kind=kind, target=path, label=os.path.basename(path))


def openpath(path, cwd=None):
    if IS_WIN:
        if path.lower().endswith((".bat", ".cmd")):
            subprocess.Popen(["cmd", "/c", "start", "", path], cwd=cwd or os.path.dirname(path))
        else:
            os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def py_for(p):
    for sub in (".venv", "venv"):
        c = os.path.join(p, sub, "Scripts", "python.exe")
        if os.path.exists(c):
            return c
    return py_exe()


def start(r, p):
    k, t = r["kind"], r["target"]
    if k == "exe":
        subprocess.Popen([t], cwd=os.path.dirname(t))
    elif k == "py":
        subprocess.Popen([py_for(p), t], cwd=os.path.dirname(t), creationflags=NEWCON)
    elif k == "npm":
        if IS_WIN:
            subprocess.Popen(["cmd", "/k", "npm", "run", t], cwd=p, creationflags=NEWCON)
        else:
            subprocess.Popen(["npm", "run", t], cwd=p)
    else:
        openpath(t)


def local_info(root, name, overrides):
    p = os.path.join(root, name)
    it = dict(name=name, path=p, local=True, has_git=False, url="", origin="", msg="", commit_date="",
              created="", clone_url="", private=False, fork=False, archived=False, run=None, run_manual="", cloning="")
    try:
        it["created"] = iso(os.stat(p).st_ctime)
    except OSError:
        pass
    if os.path.exists(os.path.join(p, ".git")):
        it["has_git"] = True
        origin = norm(git(p, "remote", "get-url", "origin"))
        it["origin"] = origin
        if "github.com" in origin.lower():
            it["url"] = origin
        out = git(p, "log", "-1", "--format=%s%x1f%cI")
        if "\x1f" in out:
            it["msg"], it["commit_date"] = out.split("\x1f", 1)
    ov = overrides.get(name)
    if ov and os.path.exists(ov):
        it["run"] = from_override(ov)
        it["run_manual"] = ov
    else:
        it["run"] = detect_run(p)
    return it


# ---------- GitHub ----------
GH = dict(t=0, key=None, repos=[], commits={}, cerr="")
CLONING = {}


def gh_get(url, token):
    h = {"Accept": "application/vnd.github+json", "User-Agent": "hq-dashboard"}
    if token:
        h["Authorization"] = "Bearer " + token
    with urlopen(Request(url, headers=h), timeout=15) as r:
        return json.load(r)


GQL = ("query($c:String){viewer{repositories(first:100,after:$c,ownerAffiliations:OWNER,"
       "orderBy:{field:PUSHED_AT,direction:DESC}){pageInfo{hasNextPage endCursor}nodes{databaseId "
       "defaultBranchRef{target{...on Commit{messageHeadline committedDate}}}}}}}")


def gh_commits(token):
    res, cur = {}, None
    for _ in range(10):
        body = json.dumps({"query": GQL, "variables": {"c": cur}}).encode()
        req = Request("https://api.github.com/graphql", data=body, headers={
            "Authorization": "Bearer " + token, "User-Agent": "hq-dashboard", "Content-Type": "application/json"})
        with urlopen(req, timeout=20) as r:
            j = json.load(r)
        if j.get("errors") and not j.get("data"):
            raise RuntimeError(j["errors"][0].get("message", "GraphQL"))
        rp = j["data"]["viewer"]["repositories"]
        for n in rp["nodes"]:
            t = (n.get("defaultBranchRef") or {}).get("target") or {}
            if t.get("messageHeadline"):
                res[n["databaseId"]] = (t["messageHeadline"], t["committedDate"])
        if not rp["pageInfo"]["hasNextPage"]:
            break
        cur = rp["pageInfo"]["endCursor"]
    return res


def fetch_github(s, force=False):
    key = (s["token"], s["github_user"])
    if not (s["token"] or s["github_user"]):
        return [], ""
    if not force and GH["key"] == key and time.time() - GH["t"] < 300:
        return GH["repos"], ""
    repos, err = [], ""
    try:
        for page in range(1, 11):
            if s["token"]:
                url = "https://api.github.com/user/repos?per_page=100&affiliation=owner&sort=pushed&page=%d" % page
            else:
                url = "https://api.github.com/users/%s/repos?per_page=100&page=%d" % (s["github_user"], page)
            chunk = gh_get(url, s["token"])
            repos += chunk
            if len(chunk) < 100:
                break
    except HTTPError as e:
        err = {401: "GitHub: токен недействителен", 403: "GitHub: нет прав или превышен лимит запросов",
               404: "GitHub: пользователь не найден"}.get(e.code, "GitHub: ошибка %s" % e.code)
    except Exception as e:
        err = "GitHub: нет связи (%s)" % e
    if err:
        repos = GH["repos"] if GH["key"] == key else []
        GH.update(t=0, key=key, repos=repos)
        return repos, err
    GH.update(t=time.time(), key=key, repos=repos, commits={}, cerr="")
    if s["token"]:
        try:
            GH["commits"] = gh_commits(s["token"])
        except Exception as e:
            GH["cerr"] = "GitHub: коммиты не загружены (%s)" % e
    return repos, ""


def build(force=False):
    s = load()
    root = s["root"]
    items, err, notices = [], "", []
    locs = []
    if root and os.path.isdir(root):
        names = [n for n in sorted(os.listdir(root))
                 if os.path.isdir(os.path.join(root, n)) and not n.startswith((".", "$"))]
        with ThreadPoolExecutor(8) as ex:
            locs = list(ex.map(lambda n: local_info(root, n, s["run_overrides"]), names))
    elif root:
        err = "Папка проектов не найдена: " + root
    repos, gerr = fetch_github(s, force)
    by_url = {norm(r["html_url"]).lower(): r for r in repos}
    by_name = {r["name"].lower(): r for r in repos}
    used = set()
    for it in locs:
        r = by_url.get(it["origin"].lower()) if it["origin"] else None
        if not r and "github.com" not in it["origin"].lower():
            r = by_name.get(it["name"].lower())
        if r:
            it["url"] = r["html_url"]
            it["private"] = r.get("private", False)
            used.add(r["id"])
        it["cloning"] = "busy" if CLONING.get(it["name"]) == "busy" else ""
        items.append(it)
    for r in repos:
        if r["id"] in used:
            continue
        if not s["show_forks"] and (r.get("fork") or r.get("archived")):
            continue
        cm = GH["commits"].get(r["id"])
        items.append(dict(name=r["name"], path="", local=False, has_git=True, url=r["html_url"],
                          clone_url=r["clone_url"], origin="", commit_known=bool(cm),
                          msg=cm[0] if cm else (r.get("description") or ""),
                          commit_date=cm[1] if cm else (r.get("pushed_at") or ""), created=r.get("created_at") or "",
                          private=r.get("private", False), fork=r.get("fork", False),
                          archived=r.get("archived", False), run=None, run_manual="",
                          cloning="busy" if CLONING.get(r["name"]) == "busy" else ""))
    for n, v in list(CLONING.items()):
        if v.startswith("error"):
            notices.append("Не удалось клонировать %s: %s" % (n, v[6:]))
            del CLONING[n]
    return dict(items=items, error=err, gh_error=gerr or GH.get("cerr", ""), notices=notices, cloning=any(v == "busy" for v in CLONING.values()))


def public_settings():
    s = load()
    return dict(root=s["root"], github_user=s["github_user"], show_forks=s["show_forks"], sort_by=s["sort_by"],
                group=s["group"], has_token=bool(s["token"]), git_found=bool(GIT), data_file=DATA)


# ---------- действия ----------
def proj(name):
    s = load()
    name = os.path.basename(str(name))
    p = os.path.join(s["root"], name) if s["root"] else ""
    return s, name, (p if p and os.path.isdir(p) else None)


def a_settings(b):
    s = load()
    for k in ("root", "github_user"):
        if k in b:
            s[k] = str(b[k]).strip().strip('"')
    if "show_forks" in b:
        s["show_forks"] = bool(b["show_forks"])
    if b.get("sort_by") in ("name", "created", "commit"):
        s["sort_by"] = b["sort_by"]
    if b.get("group") in ("local", "remote", "none"):
        s["group"] = b["group"]
    if b.get("clear_token"):
        s["token"] = ""
    elif b.get("token"):
        s["token"] = str(b["token"]).strip()
    save(s)
    GH["t"] = 0
    return dict(ok=True)


def a_launch(b):
    s, name, p = proj(b.get("name"))
    if not p:
        return dict(ok=False, msg="Папка проекта не найдена")
    ov = s["run_overrides"].get(name)
    r = from_override(ov) if ov and os.path.exists(ov) else detect_run(p)
    if not r:
        return dict(ok=False, msg="Не найден файл запуска. Укажите его кнопкой с карандашом")
    try:
        start(r, p)
    except Exception as e:
        return dict(ok=False, msg="Не удалось запустить: %s" % e)
    return dict(ok=True, msg="Запущено: " + r["label"])


def a_openurl(b):
    url = str(b.get("url") or "")
    if not url.startswith("https://github.com/"):
        return dict(ok=False, msg="Неверный адрес")
    webbrowser.open(url)
    return dict(ok=True)


def a_folder(b):
    s, name, p = proj(b.get("name"))
    if not p:
        return dict(ok=False, msg="Папка не найдена")
    openpath(p)
    return dict(ok=True)


def a_setrun(b):
    s, name, p = proj(b.get("name"))
    if not p:
        return dict(ok=False, msg="Папка проекта не найдена")
    path = str(b.get("path") or "").strip().strip('"')
    if path:
        if not os.path.isfile(path):
            return dict(ok=False, msg="Файл не найден")
        s["run_overrides"][name] = os.path.normpath(path)
    else:
        s["run_overrides"].pop(name, None)
    save(s)
    return dict(ok=True)


PICK = ("import sys,tkinter as tk\nfrom tkinter import filedialog as fd\n"
        "r=tk.Tk();r.withdraw();r.attributes('-topmost',True)\n"
        "i=sys.argv[1] if len(sys.argv)>1 else ''\n"
        "print(fd.askdirectory(initialdir=i or None) if sys.argv[2]=='dir' else fd.askopenfilename(initialdir=i or None))")


def a_pick(b):
    init = str(b.get("initial") or "")
    if not os.path.isdir(init):
        init = os.path.dirname(init) if os.path.isdir(os.path.dirname(init)) else ""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run([py_exe(), "-c", PICK, init, b.get("kind", "file")], capture_output=True,
                           env=env, timeout=600, creationflags=NOWIN)
        path = r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        path = ""
    return dict(ok=True, path=os.path.normpath(path) if path else "")


def a_clone(b):
    s = load()
    name = os.path.basename(str(b.get("name")))
    url = str(b.get("url") or "")
    if not s["root"] or not os.path.isdir(s["root"]):
        return dict(ok=False, msg="Сначала укажите папку проектов в настройках")
    if not GIT:
        return dict(ok=False, msg="Git не найден. Установите Git for Windows или GitHub Desktop")
    if not url.startswith("https://github.com/"):
        return dict(ok=False, msg="Неверный адрес репозитория")
    dest = os.path.join(s["root"], name)
    if os.path.exists(dest):
        return dict(ok=False, msg="Папка уже существует")
    if CLONING.get(name) == "busy":
        return dict(ok=True, msg="Уже клонируется")
    CLONING[name] = "busy"
    cmd = [GIT]
    if s["token"]:
        tok = base64.b64encode(("x-access-token:" + s["token"]).encode()).decode()
        cmd += ["-c", "http.extraHeader=Authorization: Basic " + tok]
    cmd += ["clone", url, dest]

    def work():
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=3600, creationflags=NOWIN)
            CLONING[name] = "" if r.returncode == 0 else "error:" + (r.stderr or "")[-200:].strip()
        except Exception as e:
            CLONING[name] = "error:" + str(e)
    threading.Thread(target=work, daemon=True).start()
    return dict(ok=True, msg="Клонирование началось")


ROUTES = {"/api/settings": a_settings, "/api/launch": a_launch, "/api/folder": a_folder,
          "/api/setrun": a_setrun, "/api/pick": a_pick, "/api/clone": a_clone, "/api/openurl": a_openurl}

PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>HQ — штаб проектов</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#0b1020;--p:#141b2d;--p2:#1a2339;--bd:#27324d;--tx:#e4e9f5;--mu:#8793b0;--ac:#4d7cff}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{font:14px/1.4 "Segoe UI",system-ui,sans-serif;color:var(--tx);display:flex;flex-direction:column;
background:radial-gradient(130% 100% at 0% 0%,#1c2c5c 0%,transparent 70%),radial-gradient(120% 100% at 100% 100%,#152a52 0%,transparent 70%),var(--bg);background-attachment:fixed}
.panel{background:var(--p);border:1px solid var(--bd);border-radius:12px;box-shadow:0 6px 22px rgba(0,0,0,.38)}
.side{width:68px;padding:12px 0 12px 12px;flex:none}
.side .panel{height:100%;padding:10px 0;display:flex;flex-direction:column;align-items:center;gap:8px}
main{flex:1;min-width:0;padding:12px;display:flex;flex-direction:column;gap:12px}
.top{padding:10px 14px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.top h1{font-size:16px;margin:0 auto 0 0;letter-spacing:.3px}
input,select{background:#0f1628;color:var(--tx);border:1px solid var(--bd);border-radius:8px;padding:7px 10px;font:inherit;outline:none}
input:focus,select:focus{border-color:var(--ac)}
input[type=checkbox]{width:16px;height:16px;padding:0}
#list{flex:1;overflow:auto;display:flex;flex-direction:column;gap:10px;padding:2px 4px 2px 0}
#list.busy{opacity:.55}
.card{display:flex;align-items:center;gap:14px;padding:12px 14px;transition:border-color .15s}
.card:hover{border-color:#3a4a73}
.card.remote{border-style:dashed}
.info{flex:1;min-width:0}.name{font-weight:600;font-size:15px}
.sub{color:var(--mu);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acts{display:flex;gap:8px;align-items:center}
.ib{width:38px;height:38px;border-radius:10px;border:1px solid var(--bd);background:var(--p2);display:grid;
place-items:center;cursor:pointer;color:var(--c,#cfd8ee);padding:0}
.ib svg{width:20px;height:20px}
.ib:hover:not(:disabled){border-color:var(--c);filter:brightness(1.25)}
.ib:disabled{opacity:.25;cursor:not-allowed}
.play{--c:#3ddc84;border-radius:50%}.folder{--c:#f5b942}.gh{--c:#d5dcf0}.dl{--c:#4d7cff}.edit{--c:#8793b0;width:30px;height:30px}
.edit svg{width:15px;height:15px}.spin{animation:sp 1s linear infinite}@keyframes sp{to{transform:rotate(360deg)}}
.btn{background:var(--p2);color:var(--tx);border:1px solid var(--bd);border-radius:8px;padding:7px 14px;cursor:pointer;font:inherit}
.btn:hover{border-color:var(--ac)}.btn.primary{background:var(--ac);border-color:var(--ac);color:#fff}
.banner{padding:10px 14px;color:#ffd48a;border-color:#6b5320}.banner.err{color:#ff9a9a;border-color:#6b2a2a}
.empty{padding:40px;text-align:center;color:var(--mu)}
#ov{position:fixed;inset:0;background:rgba(4,7,14,.66);backdrop-filter:blur(3px);display:none;place-items:center;z-index:5}
.modal{width:min(540px,92vw);padding:20px;display:flex;flex-direction:column;gap:10px}
.modal h2{margin:0 0 4px;font-size:17px}.modal label{color:var(--mu);font-size:13px;margin-top:4px}
.row{display:flex;gap:8px}.row input{flex:1;min-width:0}.foot{display:flex;gap:8px;justify-content:flex-end;margin-top:8px}
.muted{color:var(--mu);font-size:13px;margin:0}.chk{display:flex;gap:8px;align-items:center;color:var(--tx)}
#toast{position:fixed;right:16px;bottom:16px;display:flex;flex-direction:column;gap:8px;z-index:9}
.t{padding:10px 14px;background:var(--p2);border:1px solid var(--bd);border-radius:10px;box-shadow:0 6px 22px rgba(0,0,0,.5);max-width:420px}
.t.bad{border-color:#7a2f2f;color:#ffb0b0}
::-webkit-scrollbar{width:10px}::-webkit-scrollbar-thumb{background:#27324d;border-radius:8px}
.top{position:relative}#filters{display:contents}#bflt{display:none}
.top.measure{flex-wrap:nowrap}.top.measure>*,.top.measure #filters>*{flex:none}
.top.compact{flex-wrap:nowrap}.top.compact #bflt{display:grid}.top.compact h1{margin:0}
.top.compact #q{flex:1;width:auto!important;min-width:0}
.top.compact #filters{display:none;position:absolute;right:10px;top:100%;margin-top:8px;z-index:4;flex-direction:column;gap:8px;
padding:12px;background:var(--p);border:1px solid var(--bd);border-radius:12px;box-shadow:0 10px 30px rgba(0,0,0,.55);width:min(260px,90vw)}
.top.compact #filters.open{display:flex}.top.compact #filters select,.top.compact #filters .ib{width:100%}
@media(max-width:640px){main{padding:10px 8px}.card{flex-wrap:wrap}.acts{width:100%;justify-content:flex-end}}
@media(max-width:420px){.top h1{display:none}}
#app{flex:1;display:flex;min-height:0}
#tb{display:none;height:34px;flex:none;background:#080c18;border-bottom:1px solid var(--bd);align-items:stretch;user-select:none}
#tb.show{display:flex}#tdrag{flex:1;display:flex;align-items:center;padding-left:14px;color:var(--mu);font-size:12px;letter-spacing:.4px}
#tb button{width:46px;border:0;background:transparent;color:#b8c2dc;cursor:pointer;display:grid;place-items:center;padding:0}
#tb button:hover{background:#1a2339}#tb button#tcls:hover{background:#d83a3a;color:#fff}#tb svg{width:12px;height:12px}
.ib,.btn,#tb,.t{user-select:none}
#cm{position:fixed;display:none;z-index:20;padding:4px;min-width:150px}
#cm button{display:block;width:100%;text-align:left;background:none;border:0;color:var(--tx);padding:7px 12px;border-radius:8px;font:inherit;cursor:pointer}
#cm button:hover:not(:disabled){background:var(--p2)}#cm button:disabled{opacity:.35;cursor:default}
</style></head><body>
<div id="tb"><div id="tdrag" class="pywebview-drag-region">HQ — штаб проектов</div>
<button id="tmin" title="Свернуть"><svg viewBox="0 0 12 12"><path d="M1 6h10" stroke="currentColor" stroke-width="1.2"/></svg></button>
<button id="tmax" title="Развернуть / восстановить"><svg viewBox="0 0 12 12"><rect x="1.5" y="1.5" width="9" height="9" fill="none" stroke="currentColor" stroke-width="1.2"/></svg></button>
<button id="tcls" title="Закрыть"><svg viewBox="0 0 12 12"><path d="M1 1l10 10M11 1L1 11" stroke="currentColor" stroke-width="1.2"/></svg></button></div>
<div id="app"><div class="side"><div class="panel"><button class="ib" id="bset" title="Настройки" style="--c:#cfd8ee"></button></div></div>
<main>
<div class="panel top"><h1>Проекты</h1>
<input id="q" placeholder="Поиск…" style="width:170px">
<button class="ib" id="bflt" title="Фильтры" style="--c:#cfd8ee"></button><div id="filters"><select id="sort"><option value="name">По имени</option><option value="created">По дате создания</option><option value="commit">По последнему коммиту</option></select>
<select id="group"><option value="local">Сначала локальные</option><option value="remote">Сначала только GitHub</option><option value="none">Вперемешку</option></select>
<button class="ib" id="bref" title="Обновить" style="--c:#4d7cff"></button></div></div>
<div id="list"></div></main></div>
<div id="cm" class="panel"><button id="cmc">Копировать</button></div>
<div id="ov"></div><div id="toast"></div>
<script>
const $=s=>document.querySelector(s);
const I={play:'<path d="M8 5v14l11-7z"/>',folder:'<path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
gh:'<path d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2c-3.3.7-4-1.6-4-1.6-.6-1.4-1.4-1.8-1.4-1.8-1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.5 1 .1-.8.4-1.3.7-1.6-2.7-.3-5.5-1.3-5.5-5.9 0-1.3.5-2.4 1.2-3.2-.1-.3-.5-1.5.1-3.2 0 0 1-.3 3.3 1.2a11.5 11.5 0 0 1 6 0C17.3 4.7 18.3 5 18.3 5c.7 1.7.3 2.9.1 3.2.8.8 1.2 1.9 1.2 3.2 0 4.6-2.8 5.6-5.5 5.9.4.4.8 1.1.8 2.2v3.3c0 .3.2.7.8.6A12 12 0 0 0 12 .3"/>',
dl:'<path d="M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z"/>',
edit:'<path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>',
flt:'<path d="M10 18h4v-2h-4v2zM3 6v2h18V6H3zm3 7h12v-2H6v2z"/>',
ref:'<path d="M17.65 6.35A7.96 7.96 0 0 0 12 4a8 8 0 1 0 7.73 10h-2.08A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>',
gear:'<path d="M19.14 12.94c.04-.3.06-.61.06-.94s-.02-.64-.07-.94l2.03-1.58a.5.5 0 0 0 .12-.64l-1.92-3.32a.5.5 0 0 0-.59-.22l-2.39.96a7 7 0 0 0-1.62-.94l-.36-2.54A.5.5 0 0 0 13.9 2h-3.84a.5.5 0 0 0-.5.42l-.36 2.54c-.59.24-1.13.56-1.62.94l-2.39-.96a.5.5 0 0 0-.59.22L2.7 8.48a.5.5 0 0 0 .12.64l2.03 1.58c-.05.3-.09.63-.09.94s.02.64.07.94l-2.03 1.58a.5.5 0 0 0-.12.64l1.92 3.32c.12.22.37.29.59.22l2.39-.96c.5.38 1.03.7 1.62.94l.36 2.54c.05.24.26.42.5.42h3.84c.25 0 .46-.18.5-.42l.36-2.54c.59-.24 1.13-.56 1.62-.94l2.39.96c.22.08.47 0 .59-.22l1.92-3.32a.5.5 0 0 0-.12-.64l-2.01-1.58zM12 15.6A3.6 3.6 0 1 1 12 8.4a3.6 3.6 0 0 1 0 7.2z"/>'};
const ic=k=>'<svg viewBox="0 0 24 24" fill="currentColor">'+I[k]+'</svg>';
$('#bset').innerHTML=ic('gear');$('#bflt').innerHTML=ic('flt');$('#bref').innerHTML=ic('ref');
async function api(p,b){const o=b===undefined?{}:{method:'POST',headers:{'X-HQ':'1','Content-Type':'application/json'},body:JSON.stringify(b)};
const r=await fetch(p,o);return r.json()}
let S={},D={items:[]},Q='',timer=null;
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(m,bad){const e=document.createElement('div');e.className='t'+(bad?' bad':'');e.textContent=m;$('#toast').appendChild(e);setTimeout(()=>e.remove(),4200)}
function rel(iso){if(!iso)return'';const s=(Date.now()-Date.parse(iso))/1000;
if(s<60)return'только что';if(s<3600)return Math.floor(s/60)+' мин. назад';if(s<86400)return Math.floor(s/3600)+' ч. назад';
const d=s/86400;if(d<30)return Math.floor(d)+' дн. назад';if(d<365)return Math.floor(d/30)+' мес. назад';return Math.floor(d/365)+' г. назад'}
const abs=iso=>iso?new Date(iso).toLocaleDateString('ru-RU'):'';
function sorted(){let a=D.items.filter(x=>x.name.toLowerCase().includes(Q));const k=S.sort_by;
const cmp=(x,y)=>{if(k==='name')return x.name.localeCompare(y.name,'ru',{sensitivity:'base'});
const f=k==='created'?'created':'commit_date';const dx=x[f]?Date.parse(x[f]):0,dy=y[f]?Date.parse(y[f]):0;
if(dx===dy)return x.name.localeCompare(y.name,'ru',{sensitivity:'base'});return dy-dx};
const tier=x=>x.local?(x.url?1:0):2;if(S.group==='local')a.sort((x,y)=>(tier(x)-tier(y))||cmp(x,y));else if(S.group==='remote')a.sort((x,y)=>(tier(y)-tier(x))||cmp(x,y));else a.sort(cmp);return a}
const key=it=>(it.local?'L:':'R:')+it.name;
function card(it){let s1=it.msg?esc(it.msg):'';
let s2=[];if(it.commit_date)s2.push((it.local||it.commit_known?'коммит ':'обновлён ')+rel(it.commit_date)+' ('+abs(it.commit_date)+')');
if(it.created)s2.push('создан '+abs(it.created));
const k=esc(key(it));let b='';
if(it.local){const t=it.run?'Запустить: '+it.run.label+(it.run_manual?' (выбрано вручную)':' (авто)'):'Файл запуска не найден — задайте его карандашом';
b+=`<button class="ib edit" data-a="edit" data-k="${k}" title="Выбрать файл запуска">${ic('edit')}</button>`;
b+=`<button class="ib play" data-a="play" data-k="${k}" title="${esc(t)}" ${it.run?'':'disabled'}>${ic('play')}</button>`;
b+=`<button class="ib folder" data-a="folder" data-k="${k}" title="Открыть папку">${ic('folder')}</button>`;
b+=`<button class="ib gh" data-a="gh" data-k="${k}" title="${it.url?'Открыть на GitHub':'Нет репозитория на GitHub'}" ${it.url?'':'disabled'}>${ic('gh')}</button>`}
else{b+=`<button class="ib gh" data-a="gh" data-k="${k}" title="Открыть на GitHub">${ic('gh')}</button>`;
b+=`<button class="ib dl" data-a="clone" data-k="${k}" title="Клонировать в папку проектов" ${it.cloning?'disabled':''}>${it.cloning?'<span class="spin">'+ic('ref')+'</span>':ic('dl')}</button>`}
return `<div class="panel card ${it.local?'':'remote'}"><div class="info"><div class="name">${esc(it.name)}</div>
<div class="sub">${s1||'&nbsp;'}</div><div class="sub">${esc(s2.join(' · '))}</div></div><div class="acts">${b}</div></div>`}
function render(){$('#sort').value=S.sort_by;$('#group').value=S.group;let h='';
if(!S.git_found)h+='<div class="panel banner">Git не найден: не будут видны коммиты и клонирование. Установите Git for Windows или GitHub Desktop.</div>';
if(D.error)h+=`<div class="panel banner err">${esc(D.error)}</div>`;
if(D.gh_error)h+=`<div class="panel banner err">${esc(D.gh_error)}</div>`;
const a=sorted();
if(!S.root&&!a.length)h+='<div class="panel empty">Укажите папку с проектами в настройках (шестерёнка слева).</div>';
else if(!a.length)h+='<div class="panel empty">Проекты не найдены.</div>';
h+=a.map(card).join('');$('#list').innerHTML=h;
clearTimeout(timer);if(D.cloning)timer=setTimeout(()=>load(false),3000)}
async function load(refresh){$('#list').classList.add('busy');
try{[D,S]=await Promise.all([api('/api/projects'+(refresh?'?refresh=1':'')),api('/api/settings')])}
catch(e){toast('Нет связи с сервером',1);$('#list').classList.remove('busy');return}
(D.notices||[]).forEach(n=>toast(n,1));$('#list').classList.remove('busy');render();fit()}
function modal(h){const o=$('#ov');o.innerHTML='<div class="panel modal">'+h+'</div>';o.style.display='grid';
o.onmousedown=e=>{if(e.target===o)closeM()};return o}
function closeM(){$('#ov').style.display='none';$('#ov').innerHTML=''}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeM()});
$('#list').addEventListener('click',async e=>{const b=e.target.closest('[data-a]');if(!b||b.disabled)return;
const it=D.items.find(x=>key(x)===b.dataset.k);if(!it)return;const a=b.dataset.a;
if(a==='gh')api('/api/openurl',{url:it.url});
else if(a==='play'){const r=await api('/api/launch',{name:it.name});toast(r.msg||'Готово',!r.ok)}
else if(a==='folder'){const r=await api('/api/folder',{name:it.name});if(!r.ok)toast(r.msg,1)}
else if(a==='clone'){const r=await api('/api/clone',{name:it.name,url:it.clone_url});toast(r.msg,!r.ok);if(r.ok)load(false)}
else if(a==='edit')runModal(it)});
function runModal(it){modal(`<h2>Запуск: ${esc(it.name)}</h2>
<p class="muted">Сейчас: ${it.run?esc(it.run.label)+(it.run_manual?' (выбрано вручную)':' (определено автоматически)'):'файл запуска не найден'}</p>
<label>Файл для запуска (.exe, .bat, .py, .html)</label><div class="row"><input id="rp" value="${esc(it.run_manual)}" placeholder="Полный путь к файлу"><button class="btn" id="rb">Обзор…</button></div>
<div class="foot"><button class="btn" id="rx">Отмена</button><button class="btn" id="ra">Вернуть авто</button><button class="btn primary" id="rs">Сохранить</button></div>`);
$('#rb').onclick=async()=>{const r=await api('/api/pick',{kind:'file',initial:$('#rp').value||it.path});if(r.path)$('#rp').value=r.path};
$('#rx').onclick=closeM;
const sv=async v=>{const r=await api('/api/setrun',{name:it.name,path:v});if(!r.ok)return toast(r.msg,1);closeM();load(false)};
$('#ra').onclick=()=>sv('');$('#rs').onclick=()=>sv($('#rp').value)}
$('#bset').onclick=()=>{modal(`<h2>Настройки</h2>
<label>Папка с проектами</label><div class="row"><input id="sr" value="${esc(S.root)}" placeholder="Например: D:\\Projects"><button class="btn" id="sb">Обзор…</button></div>
<label>Имя пользователя GitHub (если нет токена — будут видны только публичные репозитории)</label><input id="su" value="${esc(S.github_user)}">
<label>Токен GitHub (Personal access token) ${S.has_token?'— сохранён':''}</label><input id="st" type="password" placeholder="${S.has_token?'оставьте пустым, чтобы не менять':'ghp_… или github_pat_…'}">
${S.has_token?'<label class="chk"><input type="checkbox" id="sc"> Удалить сохранённый токен</label>':''}
<label class="chk"><input type="checkbox" id="sf" ${S.show_forks?'checked':''}> Показывать форки и архивные репозитории</label>
<p class="muted">Данные хранятся в файле: ${esc(S.data_file)}. Не публикуйте его — там лежит токен.</p>
<div class="foot"><button class="btn" id="sx">Отмена</button><button class="btn primary" id="ss">Сохранить</button></div>`);
$('#sb').onclick=async()=>{const r=await api('/api/pick',{kind:'dir',initial:$('#sr').value});if(r.path)$('#sr').value=r.path};
$('#sx').onclick=closeM;
$('#ss').onclick=async()=>{await api('/api/settings',{root:$('#sr').value,github_user:$('#su').value,token:$('#st').value,
clear_token:!!($('#sc')&&$('#sc').checked),show_forks:$('#sf').checked});closeM();load(true)}};
$('#bref').onclick=()=>load(true);
$('#bflt').onclick=()=>$('#filters').classList.toggle('open');
document.addEventListener('click',e=>{if(!e.target.closest('#filters,#bflt'))$('#filters').classList.remove('open')});
setInterval(()=>fetch('/api/ping').catch(()=>{}),15000);
function fit(){const t=$('.top');t.classList.remove('compact');t.classList.add('measure');
const over=t.scrollWidth>t.clientWidth+1;t.classList.remove('measure');t.classList.toggle('compact',over);if(!over)$('#filters').classList.remove('open')}
window.addEventListener('resize',fit);fit();
function showTB(){$('#tb').classList.add('show');fit()}
if(window.pywebview)showTB();else window.addEventListener('pywebviewready',showTB);
$('#tmin').onclick=()=>pywebview.api.minimize();$('#tmax').onclick=()=>pywebview.api.toggle_max();
$('#tcls').onclick=()=>pywebview.api.close();$('#tdrag').ondblclick=()=>pywebview.api.toggle_max();
document.addEventListener('keydown',e=>{if(e.key==='F11'&&window.pywebview){e.preventDefault();pywebview.api.fullscreen()}});
let CT='';
document.addEventListener('contextmenu',e=>{e.preventDefault();CT=String(getSelection());const t=e.target;
if(!CT&&t.tagName==='INPUT'&&t.type!=='password')CT=t.value.substring(t.selectionStart,t.selectionEnd);
const m=$('#cm');$('#cmc').disabled=!CT;m.style.display='block';
m.style.left=Math.min(e.clientX,innerWidth-170)+'px';m.style.top=Math.min(e.clientY,innerHeight-60)+'px'});
$('#cmc').onclick=()=>{navigator.clipboard.writeText(CT).catch(()=>document.execCommand('copy'));$('#cm').style.display='none'};
document.addEventListener('mousedown',e=>{if(!e.target.closest('#cm'))$('#cm').style.display='none'});
document.addEventListener('keydown',e=>{if(e.key==='Escape')$('#cm').style.display='none'});
$('#q').oninput=e=>{Q=e.target.value.toLowerCase();render()};
$('#sort').onchange=async e=>{await api('/api/settings',{sort_by:e.target.value});S.sort_by=e.target.value;render()};
$('#group').onchange=async e=>{await api('/api/settings',{group:e.target.value});S.group=e.target.value;render()};
load(false).then(()=>{if(!S.root)$('#bset').click()});
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, body, ct="application/json", code=200):
        if not isinstance(body, (str, bytes)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ct + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        return self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")

    def do_GET(self):
        global LAST
        LAST = time.time()
        if not self.host_ok():
            return self.out({"error": "forbidden"}, code=403)
        u = urlparse(self.path)
        try:
            if u.path == "/":
                return self.out(PAGE, "text/html")
            if u.path == "/api/projects":
                return self.out(build("refresh=1" in u.query))
            if u.path == "/api/settings":
                return self.out(public_settings())
            if u.path == "/api/ping":
                return self.out({"ok": True})
        except Exception as e:
            return self.out({"error": str(e)}, code=500)
        self.out({"error": "not found"}, code=404)

    def do_POST(self):
        if not self.host_ok() or self.headers.get("X-HQ") != "1":
            return self.out({"error": "forbidden"}, code=403)
        fn = ROUTES.get(urlparse(self.path).path)
        if not fn:
            return self.out({"error": "not found"}, code=404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n) or b"{}")
            self.out(fn(b))
        except Exception as e:
            self.out(dict(ok=False, msg=str(e)), code=500)


def make_server():
    for port in range(8765, 8785):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), H)
            srv.request_queue_size = 128
            return srv, port
        except OSError:
            continue
    raise SystemExit("Не удалось занять порт 8765-8784")


def get_webview():
    try:
        import webview
        return webview
    except ImportError:
        pass
    try:
        print("Устанавливаю pywebview (один раз)...")
        subprocess.run([py_exe(), "-m", "pip", "install", "pywebview"], capture_output=True, timeout=300,
                       creationflags=NOWIN)
        import importlib
        importlib.invalidate_caches()
        import webview
        return webview
    except Exception as e:
        print("pywebview недоступен:", e)
        return None


class Api:
    def __init__(self):
        self._win = None
        self._max = True

    def minimize(self):
        self._win.minimize()

    def toggle_max(self):
        if self._max:
            self._win.restore()
        else:
            self._win.maximize()
        self._max = not self._max

    def fullscreen(self):
        self._win.toggle_fullscreen()

    def close(self):
        self._win.destroy()


def main():
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.path.join(APP_DIR, "hq.log"), "a", encoding="utf-8", buffering=1)
    protect_data_file()
    srv, port = make_server()
    url = "http://127.0.0.1:%d" % port
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "HQ:", url, "| git:", GIT or "не найден")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    wv = get_webview()
    if wv:
        api = Api()
        kw = dict(width=1100, height=760, min_size=(400, 480), background_color="#0b1020", js_api=api,
                  frameless=True, easy_drag=False, maximized=True, text_select=True)
        late = None
        try:
            win = wv.create_window("HQ - штаб проектов", url, **kw)
        except TypeError:
            kw.pop("maximized", None)
            kw.pop("easy_drag", None)
            win = wv.create_window("HQ - штаб проектов", url, **kw)
            late = lambda: win.maximize()
        api._win = win
        if late:
            wv.start(late)
        else:
            wv.start()
    else:
        webbrowser.open(url)
        while time.time() - LAST < 150:
            time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        msg = traceback.format_exc()
        try:
            with open(os.path.join(APP_DIR, "hq.log"), "a", encoding="utf-8") as f:
                f.write(msg)
        except Exception:
            pass
        if IS_WIN:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, msg[-700:], "HQ: ошибка", 0x10)
            except Exception:
                pass
        else:
            print(msg)
