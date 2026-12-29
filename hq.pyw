# -*- coding: utf-8 -*-
"""HQ - штаб проектов. Запуск: двойной щелчок по hq.pyw (Python 3.8+; pywebview установится сам при первом запуске)
Все настройки и токен хранятся в hq_data.json рядом с этим файлом."""
import sys, os, re, json, glob, base64, shutil, socket, threading, subprocess, time, webbrowser
import zipfile, tarfile, zlib, difflib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(APP_DIR, "hq_data.json")
DEFAULTS = dict(root="", github_user="", token="", show_forks=False,
                sort_by="commit", group="local", run_overrides={},
                downloads="", intake=True, intake_all=True, dismissed=[], intake_history={}, theme=None, sound=True, ops=[], moved=[], fullscreen=False, archive_after="trash", archive_dir="")

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
THEME_DEFAULT = dict(preset="Синяя ночь", base="Синяя ночь", mode="gradient", c1="#0b1020", c2="#1c2c5c", panel="#141b2d",
                     accent="#4d7cff", text="#e4e9f5", text_auto=True, speed=30, size=50, glass=False)


def clean_theme(t):
    out = dict(THEME_DEFAULT)
    if not isinstance(t, dict):
        return out
    for k in ("c1", "c2", "panel", "accent", "text"):
        if isinstance(t.get(k), str) and HEX.match(t[k]):
            out[k] = t[k].lower()
    if t.get("mode") in ("solid", "gradient", "anim"):
        out["mode"] = t["mode"]
    for k in ("speed", "size"):
        try:
            out[k] = max(0, min(100, int(t[k])))
        except Exception:
            pass
    out["text_auto"] = bool(t.get("text_auto", True))
    out["glass"] = bool(t.get("glass", False))
    if isinstance(t.get("preset"), str):
        out["preset"] = t["preset"][:40]
    if isinstance(t.get("base"), str):
        out["base"] = t["base"][:40]
    return out


def _lum(h):
    def f(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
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
    out["dismissed"] = list(out.get("dismissed") or [])
    out["intake_history"] = dict(out.get("intake_history") or {})
    out["ops"] = list(out.get("ops") or [])
    out["moved"] = list(out.get("moved") or [])
    out["theme"] = clean_theme(out.get("theme"))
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
              created="", clone_url="", private=False, fork=False, archived=False, run=None, run_manual="", cloning="", dirty=0, ahead=0, behind=0, upstream=False, branch="")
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
        stt = parse_status(git(p, "status", "-sb", "--porcelain=v1"))
        it.update(dirty=len(stt["files"]), ahead=stt["ahead"], behind=stt["behind"],
                  upstream=stt["upstream"], branch=stt["branch"])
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
                group=s["group"], has_token=bool(s["token"]), downloads=downloads_dir(s),
                intake=s["intake"], intake_all=s["intake_all"], sound=s["sound"], fullscreen=s["fullscreen"],
                archive_after=s["archive_after"], archive_dir=s["archive_dir"], git_found=bool(GIT), data_file=DATA)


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
    if "downloads" in b:
        s["downloads"] = str(b["downloads"]).strip().strip('"')
    for k in ("intake", "intake_all"):
        if k in b:
            s[k] = bool(b[k])
    if "sound" in b:
        s["sound"] = bool(b["sound"])
    if "fullscreen" in b:
        s["fullscreen"] = bool(b["fullscreen"])
    if b.get("archive_after") in ("trash", "folder", "keep"):
        s["archive_after"] = b["archive_after"]
    if "archive_dir" in b:
        s["archive_dir"] = str(b["archive_dir"]).strip().strip('"')
    if isinstance(b.get("theme"), dict):
        s["theme"] = clean_theme(b["theme"])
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



# ---------- архивы из «Загрузок» ----------
ARCH_EXT = (".zip", ".tar.gz", ".tgz", ".tar")
MEMB = {}


def default_downloads():
    if IS_WIN:
        try:
            import ctypes, uuid
            from ctypes import c_void_p, c_wchar_p, POINTER, byref
            g = ctypes.create_string_buffer(uuid.UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
            sh = ctypes.windll.shell32.SHGetKnownFolderPath
            sh.argtypes = [c_void_p, ctypes.c_uint32, c_void_p, POINTER(c_wchar_p)]
            ptr = c_wchar_p()
            if sh(ctypes.addressof(g), 0, None, byref(ptr)) == 0 and ptr.value:
                path = ptr.value
                ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(ptr, c_void_p))
                return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def downloads_dir(s):
    return s["downloads"] or default_downloads()


class Arch:
    def __init__(self, path):
        self.z = zipfile.ZipFile(path) if path.lower().endswith(".zip") else None
        self.t = None if self.z else tarfile.open(path)

    def close(self):
        (self.z or self.t).close()

    def entries(self):
        out = []
        if self.z:
            for i in self.z.infolist():
                out.append((i, i.filename, i.is_dir(), i.file_size, i.CRC))
        else:
            for m in self.t.getmembers():
                if m.isfile() or m.isdir():
                    out.append((m, m.name, m.isdir(), m.size, None))
        return out

    def open(self, m):
        return self.z.open(m) if self.z else self.t.extractfile(m)


def arch_base(fn):
    low = fn.lower()
    for e in (".tar.gz", ".tgz", ".tar", ".zip"):
        if low.endswith(e):
            return fn[:-len(e)]
    return fn


def flat(s):
    return re.sub(r"[^0-9a-zа-яё]", "", s.lower())


def canon(s):
    s = s.lower().strip()
    for _ in range(4):
        o = s
        s = re.sub(r"\s*\(\d+\)$", "", s)
        s = re.sub(r"[\s._-]+(?:v|ver|version)?\d+(?:[._]\d+)*[a-z]?$", "", s)
        s = re.sub(r"[\s._-]+(?:main|master|final|new|latest|copy|backup|release|fixed|updated)$", "", s)
        if s == o:
            break
    return flat(s)


def split_root(entries):
    clean = []
    for e in entries:
        n = e[1].replace("\\", "/")
        while n.startswith("./"):
            n = n[2:]
        n = n.lstrip("/")
        if not n or n.startswith("__MACOSX/") or n.endswith(".DS_Store") or n.endswith("Thumbs.db"):
            continue
        clean.append((e[0], n.rstrip("/"), e[2], e[3], e[4]))
    roots = {x[1].split("/")[0] for x in clean}
    strip = None
    if len(roots) == 1 and any("/" in x[1] for x in clean):
        strip = roots.pop()
    return clean, strip


def arch_info(path, st):
    k = (path, st.st_mtime, st.st_size)
    if k in MEMB:
        return MEMB[k]
    info = dict(top=set(), root=None)
    try:
        limit = 800 * 1024 * 1024 if path.lower().endswith(".zip") else 200 * 1024 * 1024
        if st.st_size < limit:
            a = Arch(path)
            try:
                clean, strip = split_root(a.entries())
            finally:
                a.close()
            prefix = (strip + "/") if strip else ""
            top = set()
            for _m, n, _d, _s, _c in clean:
                if strip and n == strip:
                    continue
                rel = n[len(prefix):] if prefix and n.startswith(prefix) else n
                first = rel.split("/")[0].lower()
                if first and first != ".git":
                    top.add(first)
            info = dict(top=top, root=strip)
    except Exception:
        pass
    MEMB[k] = info
    return info


def suggest(fn, info, projects, root, history):
    base = arch_base(fn)
    cands = {flat(base), canon(base)}
    if info["root"]:
        cands |= {flat(info["root"]), canon(info["root"])}
    cands.discard("")
    h = history.get(canon(base))
    if h and h in projects:
        return h, "как в прошлый раз"
    best = ("", 0, "")
    for p in projects:
        pf = flat(p)
        if not pf:
            continue
        sc, why = 0, ""
        if pf in cands:
            sc, why = 3, "по названию"
        else:
            top = info["top"]
            if top:
                try:
                    pt = {x.lower() for x in os.listdir(os.path.join(root, p))}
                except OSError:
                    pt = set()
                sh = len(top & pt)
                if sh >= 2 and sh / len(top) >= 0.5:
                    sc, why = 2.5 + min(sh, 50) / 100, "по содержимому"
            if not sc:
                if any(len(x) >= 4 and len(pf) >= 4 and (pf in x or x in pf) for x in cands):
                    sc, why = 2, "похоже на название"
                else:
                    r = max((difflib.SequenceMatcher(None, pf, x).ratio() for x in cands), default=0)
                    if r >= 0.82:
                        sc, why = 1, "похоже на название"
        if sc > best[1]:
            best = (p, sc, why)
    return best[0], best[2]


def akey(path):
    st = os.stat(path)
    return "%s|%d|%d" % (os.path.basename(path), st.st_size, int(st.st_mtime))


def list_projects(s):
    r = s["root"]
    if r and os.path.isdir(r):
        return sorted(n for n in os.listdir(r) if os.path.isdir(os.path.join(r, n)) and not n.startswith((".", "$")))
    return []


def intake(s):
    if not s["intake"]:
        return dict(enabled=False, items=[], projects=[])
    d = downloads_dir(s)
    projects = list_projects(s)
    try:
        ents = list(os.scandir(d))
    except OSError:
        return dict(enabled=True, items=[], projects=projects, error="Папка загрузок недоступна: " + d)
    now = time.time()
    dis = set(s["dismissed"])
    cand = []
    for e in ents:
        if not e.is_file() or not e.name.lower().endswith(ARCH_EXT):
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        stamp = max(st.st_mtime, st.st_ctime)
        key = "%s|%d|%d" % (e.name, st.st_size, int(st.st_mtime))
        if st.st_size == 0 or now - stamp > 14 * 86400 or key in dis:
            continue
        cand.append((stamp, e, st, key))
    cand.sort(key=lambda x: -x[0])
    items = []
    for stamp, e, st, key in cand[:20]:
        sg, why = ("", "")
        if projects:
            sg, why = suggest(e.name, arch_info(e.path, st), projects, s["root"], s["intake_history"])
        if not sg and not s["intake_all"]:
            continue
        items.append(dict(id=key, name=e.name, path=e.path, size=st.st_size, mtime=iso(stamp), suggest=sg, reason=why))
    mv_keep, mv_changed = [], False
    for m in s["moved"]:
        try:
            st = os.stat(m["path"])
        except OSError:
            mv_changed = True
            continue
        mv_keep.append(m)
        items.append(dict(id="m|" + m["path"], name=os.path.basename(m["path"]), path=m["path"], size=st.st_size,
                          mtime=iso(max(st.st_mtime, st.st_ctime)), suggest=m["project"],
                          reason="в папке проекта", moved=True))
    if mv_changed:
        s["moved"] = mv_keep
        save(s)
    names = {e.name for e in ents}
    keep = [k for k in s["dismissed"] if k.split("|")[0] in names]
    if len(keep) != len(s["dismissed"]):
        s["dismissed"] = keep
        save(s)
    return dict(enabled=True, items=items, projects=projects)


def valid_arch(s, path):
    p = os.path.abspath(str(path or ""))
    nc = os.path.normcase
    ok = nc(os.path.dirname(p)) == nc(os.path.abspath(downloads_dir(s)))
    if not ok:
        ok = any(nc(os.path.abspath(m["path"])) == nc(p) for m in s["moved"])
    if not ok or not os.path.isfile(p) or not p.lower().endswith(ARCH_EXT):
        return None
    return p


def remember(s, fn, project):
    s["intake_history"][canon(arch_base(fn))] = project
    if len(s["intake_history"]) > 300:
        for k in list(s["intake_history"])[:50]:
            s["intake_history"].pop(k, None)


def unique(path):
    if not os.path.exists(path):
        return path
    d, n = os.path.split(path)
    base = arch_base(n)
    ext = n[len(base):]
    i = 2
    while os.path.exists(os.path.join(d, "%s (%d)%s" % (base, i, ext))):
        i += 1
    return os.path.join(d, "%s (%d)%s" % (base, i, ext))


def same_file(a, m, dest, size, crc):
    try:
        if os.path.getsize(dest) != size:
            return False
        if crc is None:
            crc, f = 0, a.open(m)
            for chunk in iter(lambda: f.read(1 << 20), b""):
                crc = zlib.crc32(chunk, crc)
            crc &= 0xFFFFFFFF
        c2 = 0
        with open(dest, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                c2 = zlib.crc32(chunk, c2)
        return (c2 & 0xFFFFFFFF) == crc
    except OSError:
        return False


def plan_items(a, pd):
    clean, strip = split_root(a.entries())
    if strip and os.path.isdir(os.path.join(pd, strip)):
        strip = None
    prefix = (strip + "/") if strip else ""
    base = os.path.normpath(pd)
    items, cnt = [], dict(new=0, changed=0, same=0, skipped=0)
    changed_names = []
    for m, n, isdir, size, crc in clean:
        if strip and n == strip:
            continue
        rel = n[len(prefix):] if prefix and n.startswith(prefix) else n
        parts = [x for x in rel.split("/") if x]
        if not parts or parts[0].lower() == ".git" or ".." in parts:
            cnt["skipped"] += 1
            continue
        dest = os.path.normpath(os.path.join(pd, *parts))
        if not (dest + os.sep).startswith(base + os.sep):
            cnt["skipped"] += 1
            continue
        rel = "/".join(parts)
        if isdir:
            items.append((m, rel, dest, True, "dir"))
            continue
        status = "new"
        if os.path.isfile(dest):
            status = "same" if same_file(a, m, dest, size, crc) else "changed"
        cnt[status] += 1
        if status == "changed" and len(changed_names) < 8:
            changed_names.append(rel)
        items.append((m, rel, dest, False, status))
    return dict(items=items, strip=strip, changed_names=changed_names, **cnt)


def intake_args(b):
    s = load()
    p = valid_arch(s, b.get("path"))
    _s, name, pd = proj(b.get("project"))
    return s, p, name, pd


def a_intake_move(b):
    s, p, name, pd = intake_args(b)
    if not p or not pd:
        return dict(ok=False, msg="Выберите проект и убедитесь, что архив ещё в загрузках")
    try:
        dest = unique(os.path.join(pd, os.path.basename(p)))
        shutil.move(p, dest)
    except Exception as e:
        return dict(ok=False, msg="Не удалось перенести: %s" % e)
    s["moved"] = [m for m in s["moved"] if os.path.normcase(os.path.abspath(m["path"])) != os.path.normcase(os.path.abspath(dest))]
    s["moved"].append(dict(path=dest, project=name))
    remember(s, os.path.basename(p), name)
    save(s)
    return dict(ok=True, msg="Архив перенесён в папку «%s». Его можно распаковать прямо там" % name)


def a_intake_preview(b):
    s, p, name, pd = intake_args(b)
    if not p or not pd:
        return dict(ok=False, msg="Выберите проект и убедитесь, что архив ещё в загрузках")
    try:
        a = Arch(p)
        try:
            pl = plan_items(a, pd)
        finally:
            a.close()
    except Exception as e:
        return dict(ok=False, msg="Не удалось прочитать архив: %s" % e)
    has_git = os.path.isdir(os.path.join(pd, ".git"))
    dirty = len(git(pd, "status", "--porcelain").splitlines()) if has_git else 0
    return dict(ok=True, new=pl["new"], changed=pl["changed"], same=pl["same"], skipped=pl["skipped"],
                strip=pl["strip"] or "", changed_names=pl["changed_names"], has_git=has_git, dirty=dirty,
                backup_dir=os.path.join(s["root"], ".hq_backups", name))


def crc_of(path):
    c = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            c = zlib.crc32(chunk, c)
    return c & 0xFFFFFFFF


def copy_crc(src, dst):
    c = 0
    with open(dst, "wb") as out:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            out.write(chunk)
            c = zlib.crc32(chunk, c)
    return c & 0xFFFFFFFF


def prune_ops(s):
    now, keep = time.time(), []
    for i, o in enumerate(s["ops"]):
        try:
            age = now - os.path.getmtime(o["dir"])
        except OSError:
            continue
        if i >= 20 or age > 14 * 86400:
            shutil.rmtree(o["dir"], ignore_errors=True)
            continue
        keep.append(o)
    s["ops"] = keep


def to_recycle(path):
    if not IS_WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class FO(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
        op = FO()
        op.wFunc = 3
        op.pFrom = wintypes.LPCWSTR(os.path.abspath(path) + "\0")
        op.fFlags = 0x40 | 0x10 | 0x4 | 0x400
        r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return r == 0 and not op.fAnyOperationsAborted and not os.path.exists(path)
    except Exception:
        return False


def a_intake_extract(b):
    s, p, name, pd = intake_args(b)
    if not p or not pd:
        return dict(ok=False, msg="Выберите проект и убедитесь, что архив ещё существует")
    want_backup = bool(b.get("backup", True))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    opid = "%s-%d" % (stamp, int(time.time() * 1000) % 100000)
    bdir = os.path.join(s["root"], ".hq_backups", name, stamp)
    added, replaced = [], []
    try:
        os.makedirs(bdir, exist_ok=True)
        a = Arch(p)
        try:
            pl = plan_items(a, pd)
            for m, rel, dest, isdir, status in pl["items"]:
                if isdir:
                    os.makedirs(dest, exist_ok=True)
                    continue
                if status == "same":
                    continue
                saved = False
                if status == "changed" and want_backup:
                    bp = os.path.join(bdir, "files", *rel.split("/"))
                    os.makedirs(os.path.dirname(bp), exist_ok=True)
                    shutil.copy2(dest, bp)
                    saved = True
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with a.open(m) as src:
                    crc = copy_crc(src, dest)
                (added if status == "new" else replaced).append(dict(rel=rel, crc=crc, saved=saved))
        finally:
            a.close()
    except Exception as e:
        return dict(ok=False, msg="Ошибка распаковки: %s" % e)
    stored, note, how, key = "", "", "keep", akey(p)
    mode = s["archive_after"]
    try:
        if mode == "trash":
            if not to_recycle(p):
                raise OSError("корзина недоступна")
            how = "trash"
        elif mode == "folder":
            sd = s["archive_dir"] or os.path.join(s["root"], ".hq_archives")
            os.makedirs(sd, exist_ok=True)
            stored = shutil.move(p, unique(os.path.join(sd, os.path.basename(p))))
            how = "folder"
    except Exception as e:
        try:
            sd = os.path.join(bdir, "_archive")
            os.makedirs(sd, exist_ok=True)
            stored = shutil.move(p, unique(os.path.join(sd, os.path.basename(p))))
            how = "folder"
            note = ". Не удалось выполнить выбранное действие (%s) — архив перенесён в копии откатов" % e
        except Exception as e2:
            note = ". Архив убрать не удалось: %s" % e2
    if how == "keep" and key not in s["dismissed"] and os.path.exists(p):
        s["dismissed"].append(key)
    with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(dict(added=added, replaced=replaced, archive_orig=p, archive_stored=stored,
                       archive_how=how, archive_key=key, project=name, archive=os.path.basename(p)), f, ensure_ascii=False)
    nc = os.path.normcase
    s["moved"] = [m for m in s["moved"] if nc(os.path.abspath(m["path"])) != nc(os.path.abspath(p))]
    s["ops"].insert(0, dict(id=opid, ts=iso(time.time()), project=name, archive=os.path.basename(p), dir=bdir,
                            added=len(added), replaced=len(replaced)))
    prune_ops(s)
    remember(s, os.path.basename(p), name)
    save(s)
    return dict(ok=True, op=opid, msg="«%s»: добавлено %d, заменено %d%s" % (name, len(added), len(replaced), note))


def a_undo(b):
    s = load()
    op = next((o for o in s["ops"] if o["id"] == b.get("id")), None)
    if not op or not os.path.isdir(op["dir"]):
        return dict(ok=False, msg="Копии для отката уже удалены")
    try:
        with open(os.path.join(op["dir"], "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
    except Exception:
        return dict(ok=False, msg="Не найден журнал распаковки")
    pd = os.path.join(s["root"], op["project"])
    if not os.path.isdir(pd):
        return dict(ok=False, msg="Папка проекта не найдена")
    restored = removed = 0
    skipped = []
    for it in man["replaced"]:
        parts = it["rel"].split("/")
        dest, bp = os.path.join(pd, *parts), os.path.join(op["dir"], "files", *parts)
        if not it.get("saved") or not os.path.isfile(bp):
            skipped.append(it["rel"])
            continue
        if os.path.isfile(dest) and crc_of(dest) != it["crc"]:
            skipped.append(it["rel"])
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(bp, dest)
        restored += 1
    base = os.path.normpath(pd)
    for it in man["added"]:
        dest = os.path.join(pd, *it["rel"].split("/"))
        if not os.path.isfile(dest):
            continue
        if crc_of(dest) != it["crc"]:
            skipped.append(it["rel"])
            continue
        os.remove(dest)
        removed += 1
        d = os.path.dirname(dest)
        while os.path.normpath(d) != base and os.path.normpath(d).startswith(base):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)
    stored, orig = man.get("archive_stored"), man.get("archive_orig")
    how, extra = man.get("archive_how", "folder"), ""
    dl_norm = os.path.normcase(os.path.abspath(downloads_dir(s)))
    if how == "folder" and stored and os.path.isfile(stored):
        tdir = os.path.dirname(orig) if orig and os.path.isdir(os.path.dirname(orig)) else downloads_dir(s)
        dest = unique(os.path.join(tdir, os.path.basename(stored)))
        shutil.move(stored, dest)
        if os.path.normcase(os.path.abspath(tdir)) != dl_norm:
            s["moved"].append(dict(path=dest, project=op["project"]))
    elif how == "trash":
        extra = ". Архив лежит в корзине — верните его оттуда вручную"
    elif how == "keep" and orig and os.path.isfile(orig):
        k = man.get("archive_key")
        s["dismissed"] = [x for x in s["dismissed"] if x != k]
        if os.path.normcase(os.path.abspath(os.path.dirname(orig))) != dl_norm:
            s["moved"].append(dict(path=orig, project=op["project"]))
    s["ops"] = [o for o in s["ops"] if o["id"] != op["id"]]
    if not skipped:
        shutil.rmtree(op["dir"], ignore_errors=True)
    save(s)
    msg = "Откат «%s»: возвращено %d, удалено %d" % (op["archive"], restored, removed)
    if skipped:
        msg += ", не тронуто (изменены позже): %d" % len(skipped)
    return dict(ok=True, msg=msg + extra)


def a_ops():
    s = load()
    prune_ops(s)
    save(s)
    return dict(items=[dict(id=o["id"], ts=o["ts"], project=o["project"], archive=o["archive"],
                            added=o["added"], replaced=o["replaced"]) for o in s["ops"]])


def a_intake_dismiss(b):
    s = load()
    p = valid_arch(s, b.get("path"))
    if not p:
        return dict(ok=False, msg="Архив не найден")
    nc = os.path.normcase
    if any(nc(os.path.abspath(m["path"])) == nc(p) for m in s["moved"]):
        s["moved"] = [m for m in s["moved"] if nc(os.path.abspath(m["path"])) != nc(p)]
    else:
        k = akey(p)
        if k not in s["dismissed"]:
            s["dismissed"].append(k)
    save(s)
    return dict(ok=True)


# ---------- коммит и отправка ----------
def parse_status(out):
    lines = out.splitlines()
    head = lines[0] if lines and lines[0].startswith("##") else ""
    files = [ln for ln in lines if not ln.startswith("##") and ln.strip()]
    ahead = behind = 0
    m = re.search(r"\[(.*)\]", head)
    if m:
        a = re.search(r"ahead (\d+)", m.group(1))
        bb = re.search(r"behind (\d+)", m.group(1))
        ahead = int(a.group(1)) if a else 0
        behind = int(bb.group(1)) if bb else 0
    branch = head[3:].split("...")[0].split(" ")[0] if head else ""
    return dict(files=files, ahead=ahead, behind=behind, upstream="..." in head, branch=branch)


def rungit(p, args, timeout=120, cfg=()):
    if not GIT:
        return 1, "", "Git не найден"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    cmd = [GIT, "-c", "safe.directory=*", *cfg, "-C", p, *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=NOWIN, env=env)
    except subprocess.TimeoutExpired:
        return 1, "", "Время ожидания истекло"
    except Exception as e:
        return 1, "", str(e)
    return r.returncode, r.stdout.rstrip(), r.stderr.strip()


def auth_cfg(s, origin):
    if s["token"] and origin.startswith("https://github.com/"):
        tok = base64.b64encode(("x-access-token:" + s["token"]).encode()).decode()
        return ["-c", "http.extraHeader=Authorization: Basic " + tok]
    return []


SECRET_RE = re.compile(r"(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)")


def risky_files(p, lines):
    out = []
    for ln in lines[:400]:
        path = ln[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ")[-1].strip('"')
        low = os.path.basename(path).lower()
        if low in ("hq_data.json", ".env", "id_rsa", "id_ed25519") or low.startswith((".env.", "hq_data.json.")) \
                or low.endswith((".pem", ".pfx", ".p12")):
            out.append([path, "секретный файл"])
            continue
        full = os.path.join(p, path)
        if ln[:2].strip() != "D" and os.path.isfile(full) and os.path.getsize(full) < 1000000:
            try:
                with open(full, "rb") as f:
                    if SECRET_RE.search(f.read().decode("latin-1")):
                        out.append([path, "похоже на токен или ключ"])
            except OSError:
                pass
    return out


def a_git_status(b):
    s, name, p = proj(b.get("name"))
    if not p or not os.path.isdir(os.path.join(p, ".git")):
        return dict(ok=False, msg="Это не git-проект")
    origin = norm(git(p, "remote", "get-url", "origin"))
    if b.get("fetch") and origin:
        rungit(p, ["fetch", "--quiet"], timeout=60, cfg=auth_cfg(s, origin))
    st = parse_status(git(p, "status", "-sb", "--porcelain=v1", "-uall"))
    suggest = "Обновление проекта (%d файл.)" % len(st["files"]) if st["files"] else "Обновление проекта"
    for o in s["ops"]:
        if o["project"] == name and time.time() - datetime.fromisoformat(o["ts"]).timestamp() < 7200:
            suggest = "Обновление из %s" % o["archive"]
            break
    return dict(ok=True, branch=st["branch"], upstream=st["upstream"], ahead=st["ahead"], behind=st["behind"],
                files=st["files"][:40], total=len(st["files"]), risky=risky_files(p, st["files"]),
                suggest=suggest, origin=origin)


def a_git_commit(b):
    s, name, p = proj(b.get("name"))
    if not p or not os.path.isdir(os.path.join(p, ".git")):
        return dict(ok=False, msg="Это не git-проект")
    msg = str(b.get("msg") or "").strip()
    rc, out, err = rungit(p, ["status", "--porcelain=v1", "-uall"])
    files = out.splitlines()
    done = []
    if files:
        if not msg:
            return dict(ok=False, msg="Введите сообщение коммита")
        if risky_files(p, files):
            return dict(ok=False, msg="В изменениях есть секреты — отправка заблокирована")
        rc, o, e = rungit(p, ["add", "-A"])
        if rc:
            return dict(ok=False, msg="git add не удался: " + (e or o)[-300:])
        rc, o, e = rungit(p, ["commit", "-m", msg])
        if rc:
            return dict(ok=False, msg="Коммит не удался: " + (e or o)[-300:])
        done.append("коммит создан")
    if b.get("push", True):
        origin = norm(git(p, "remote", "get-url", "origin"))
        if not origin:
            return dict(ok=False, msg="У проекта нет адреса GitHub (origin)")
        up = git(p, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        args = ["push"] if up else ["push", "-u", "origin", "HEAD"]
        rc, o, e = rungit(p, args, timeout=180, cfg=auth_cfg(s, origin))
        if rc:
            low = e.lower()
            if "rejected" in low or "fetch first" in low or "non-fast-forward" in low:
                hint = "На GitHub есть новые коммиты. Сначала получите их (Fetch/Pull в GitHub Desktop)"
            elif "403" in low or "denied" in low or "permission" in low:
                hint = "Нет прав на запись. Токену нужен доступ Contents: Read and write"
            elif "authentication" in low or "terminal prompts" in low or "could not read" in low:
                hint = "Нет доступа к GitHub. Добавьте токен в настройки"
            else:
                hint = e[-300:] or "неизвестная ошибка"
            return dict(ok=False, msg=("; ".join(done) + ". " if done else "") + "Отправка не удалась: " + hint)
        done.append("отправлено на GitHub")
    if not done:
        return dict(ok=True, msg="Нечего отправлять")
    return dict(ok=True, msg=name + ": " + ", ".join(done))


def a_quit(b):
    threading.Timer(0.25, lambda: os._exit(0)).start()
    return dict(ok=True)


ROUTES = {"/api/settings": a_settings, "/api/launch": a_launch, "/api/folder": a_folder,
          "/api/setrun": a_setrun, "/api/pick": a_pick, "/api/clone": a_clone, "/api/openurl": a_openurl,
          "/api/intake_move": a_intake_move, "/api/intake_preview": a_intake_preview,
          "/api/intake_extract": a_intake_extract, "/api/intake_dismiss": a_intake_dismiss,
          "/api/undo": a_undo, "/api/git_status": a_git_status, "/api/git_commit": a_git_commit, "/api/quit": a_quit}

PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>HQ — штаб проектов</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
@property --bg{syntax:'<color>';inherits:true;initial-value:#0b1020}
@property --p{syntax:'<color>';inherits:true;initial-value:#141b2d}
@property --p2{syntax:'<color>';inherits:true;initial-value:#1a2339}
@property --bd{syntax:'<color>';inherits:true;initial-value:#27324d}
@property --tx{syntax:'<color>';inherits:true;initial-value:#e4e9f5}
@property --mu{syntax:'<color>';inherits:true;initial-value:#8793b0}
@property --ac{syntax:'<color>';inherits:true;initial-value:#4d7cff}
@property --in{syntax:'<color>';inherits:true;initial-value:#0f1628}
@property --g1{syntax:'<color>';inherits:true;initial-value:#0b1020}
@property --g2{syntax:'<color>';inherits:true;initial-value:#1c2c5c}
@property --bc{syntax:'<color>';inherits:true;initial-value:#1c2c5c}
@property --bc2{syntax:'<color>';inherits:true;initial-value:#142450}
:root{--bg:#0b1020;--p:#141b2d;--p2:#1a2339;--bd:#27324d;--tx:#e4e9f5;--mu:#8793b0;--ac:#4d7cff;--in:#0f1628;--acx:#fff;--ok:#3ddc84;--warn:#f5b942;--bad:#ff6b6b;--g1:#0b1020;--g2:#1c2c5c;--bc:#1c2c5c;--bc2:#142450;--dur:110;--bs:57vmax;
transition:--bg .5s,--p .5s,--p2 .5s,--bd .5s,--tx .5s,--mu .5s,--ac .5s,--in .5s,--g1 .8s,--g2 .8s,--bc .8s,--bc2 .8s}
:root.notr{transition:none}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{font:14px/1.4 "Segoe UI",system-ui,sans-serif;color:var(--tx);display:flex;flex-direction:column;
background:var(--bg)}
.panel{background:var(--p);border:1px solid var(--bd);border-radius:12px;box-shadow:0 6px 22px rgba(0,0,0,.38)}
.side{width:68px;padding:12px 0 12px 12px;flex:none}
.side .panel{height:100%;padding:10px 0;display:flex;flex-direction:column;align-items:center;gap:8px}
main{flex:1;min-width:0;padding:12px;display:flex;flex-direction:column;gap:12px}
.top{padding:10px 14px;display:flex;gap:10px;align-items:center;flex-wrap:nowrap}
.top h1{font-size:16px;margin:0 auto 0 0;letter-spacing:.3px}
input,select{background:var(--in);color:var(--tx);border:1px solid var(--bd);border-radius:8px;padding:7px 10px;font:inherit;outline:none}
input:focus,select:focus{border-color:var(--ac)}
input[type=checkbox]{width:16px;height:16px;padding:0}
#list{flex:1;overflow:auto;display:flex;flex-direction:column;gap:10px;padding:2px 4px 2px 0}
#list.busy{opacity:.55}
.card{display:flex;align-items:center;gap:14px;padding:12px 14px;transition:border-color .15s}
.card:hover{border-color:color-mix(in srgb,var(--bd) 55%,var(--ac))}
.card.remote{border-style:dashed}
.info{flex:1;min-width:0}.name{font-weight:600;font-size:15px}
.sub{color:var(--mu);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acts{display:flex;gap:8px;align-items:center}
.ib{width:38px;height:38px;border-radius:10px;border:1px solid var(--bd);background:var(--p2);display:grid;
place-items:center;cursor:pointer;color:var(--c,var(--tx));padding:0}
.ib svg{width:20px;height:20px}
.ib:hover:not(:disabled){border-color:var(--c);filter:brightness(1.25)}
.ib:disabled{opacity:.25;cursor:not-allowed}
.play{--c:var(--ok);border-radius:50%}.folder{--c:var(--warn)}.gh{--c:var(--tx)}.dl{--c:var(--ac)}.edit{--c:var(--mu);width:30px;height:30px}
.edit svg{width:15px;height:15px}.spin{animation:sp 1s linear infinite}@keyframes sp{to{transform:rotate(360deg)}}
.btn{background:var(--p2);color:var(--tx);border:1px solid var(--bd);border-radius:8px;padding:7px 14px;cursor:pointer;font:inherit}
.btn:hover{border-color:var(--ac)}.btn.primary{background:var(--ac);border-color:var(--ac);color:var(--acx)}
.banner{padding:10px 14px;color:var(--warn);border-color:color-mix(in srgb,var(--warn) 45%,var(--bd))}.banner.err{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,var(--bd))}
.empty{padding:40px;text-align:center;color:var(--mu)}
#ov{position:fixed;inset:0;background:rgba(4,7,14,.66);backdrop-filter:blur(3px);display:none;place-items:center;z-index:5}
.modal{width:min(540px,92vw);padding:20px;display:flex;flex-direction:column;gap:10px}
.modal h2{margin:0 0 4px;font-size:17px}.modal label{color:var(--mu);font-size:13px;margin-top:4px}
.row{display:flex;gap:8px}.row input{flex:1;min-width:0}.foot{display:flex;gap:8px;justify-content:flex-end;margin-top:8px}
.muted{color:var(--mu);font-size:13px;margin:0}.chk{display:flex;gap:8px;align-items:center;color:var(--tx)}
#toast{position:fixed;right:16px;bottom:16px;display:flex;flex-direction:column;gap:8px;z-index:9}
.t{padding:10px 14px;background:var(--p2);border:1px solid var(--bd);border-radius:10px;box-shadow:0 6px 22px rgba(0,0,0,.5);max-width:420px}
.t.bad{border-color:var(--bad);color:var(--bad)}
::-webkit-scrollbar{width:10px}::-webkit-scrollbar-thumb{background:var(--bd);border-radius:8px}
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
#intake{display:none;padding:12px;max-height:300px;overflow:auto}
.ihead{font-weight:600;margin:0 2px 10px}
.irow{display:flex;align-items:center;gap:10px;padding:8px 10px;background:var(--p2);border:1px solid var(--bd);border-radius:10px;margin-bottom:8px;flex-wrap:wrap}
.irow:last-child{margin-bottom:0}.iinfo{flex:1;min-width:180px}.isel{width:200px;max-width:100%}
.btn.mv{border-color:var(--ac);color:var(--ac)}.btn.ex{border-color:var(--ok);color:var(--ok)}
.btn:disabled{opacity:.35;cursor:not-allowed}
.ib.rm{--c:var(--bad);width:34px;height:34px;border-radius:50%;border-color:color-mix(in srgb,var(--bad) 45%,var(--bd))}
.modal{max-height:90vh;overflow:auto}.mono{font-family:Consolas,monospace;font-size:12px;color:var(--mu);word-break:break-all}
#bgfx{position:fixed;inset:0;z-index:-1;pointer-events:none;overflow:hidden;background:linear-gradient(135deg,var(--g1),var(--g2))}
.blob{position:absolute;width:var(--bs);height:var(--bs);border-radius:50%;background:radial-gradient(closest-side,var(--bc),transparent);
opacity:0;transition:opacity .9s;will-change:transform;animation-timing-function:ease-in-out;animation-iteration-count:infinite;animation-direction:alternate;animation-play-state:paused}
.b1{left:-12vmax;top:-12vmax;animation-name:d1;animation-duration:calc(var(--dur)*1s)}
.b2{right:-16vmax;bottom:-16vmax;background:radial-gradient(closest-side,var(--bc2),transparent);animation-name:d2;animation-duration:calc(var(--dur)*1.3s)}
.b3{left:28vw;top:35vh;animation-name:d3;animation-duration:calc(var(--dur)*.8s)}
.fx-anim .blob{opacity:.85;animation-play-state:running}
.paused .blob{animation-play-state:paused!important}
@keyframes d1{from{transform:translate(0,0) scale(1)}to{transform:translate(55vw,38vh) scale(1.25)}}
@keyframes d2{from{transform:translate(0,0) scale(1.1)}to{transform:translate(-52vw,-42vh) scale(.9)}}
@keyframes d3{from{transform:translate(-20vw,10vh) scale(.9)}to{transform:translate(24vw,-28vh) scale(1.3)}}
@media(prefers-reduced-motion:reduce){.blob{animation-play-state:paused!important}}
.glass .panel{background:color-mix(in srgb,var(--p) 60%,transparent);backdrop-filter:blur(16px) saturate(1.25)}
.glass .card{background:color-mix(in srgb,var(--p) 68%,transparent);backdrop-filter:none}
.glass .modal{background:color-mix(in srgb,var(--p) 88%,transparent)}
.presets{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.pre{display:flex;align-items:center;gap:8px;background:var(--p2);border:1px solid var(--bd);border-radius:10px;padding:7px;cursor:pointer;color:var(--tx);font:inherit;text-align:left}
.pre.on{border-color:var(--ac)}.pre:hover{border-color:var(--mu)}
.sw{width:38px;height:26px;border-radius:7px;border:2px solid;position:relative;flex:none;overflow:hidden}
.sw i{position:absolute;left:3px;bottom:3px;width:14px;height:9px;border-radius:3px}
.sw b{position:absolute;right:3px;top:3px;width:8px;height:8px;border-radius:50%}
.seg{display:flex;gap:3px;background:var(--in);border:1px solid var(--bd);border-radius:10px;padding:3px}
.seg button{flex:1;border:0;background:none;color:var(--mu);padding:7px;border-radius:8px;cursor:pointer;font:inherit}
.seg button.on{background:var(--ac);color:var(--acx)}
.crow{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:5px 0}
.trow{display:flex;align-items:center;gap:12px}.trow .chk{margin:0;color:var(--tx)}
input[type=color]{width:56px;height:30px;padding:2px;cursor:pointer}
input[type=range]{accent-color:var(--ac);width:55%;padding:0}
.coll{display:grid;grid-template-rows:0fr;opacity:0;transition:grid-template-rows .3s,opacity .3s}
.coll.open{grid-template-rows:1fr;opacity:1}.coll>div{overflow:hidden;min-height:0}
.chk{color:var(--tx)}
.sec{display:flex;align-items:center;gap:12px;margin:18px 0 8px;font-size:15px;font-weight:700;letter-spacing:.3px;color:var(--tx)}
.sec:before,.sec:after{content:"";flex:1;height:1px;background:var(--bd)}
.modal .sec:first-of-type{margin-top:8px}
.crows{display:flex;align-items:center}.sc{display:flex;align-items:center;gap:8px}
.hcoll{display:grid;grid-template-columns:0fr;opacity:0;transition:grid-template-columns .3s,opacity .3s}
.hcoll.open{grid-template-columns:1fr;opacity:1}.hcoll>div{overflow:hidden;min-width:0}.hcoll .sc{margin-left:22px}
.rs{width:24px;height:24px;flex:none;border-radius:50%;border:1px solid var(--bd);background:var(--p2);color:var(--mu);display:grid;place-items:center;cursor:pointer;padding:0}
.rs svg{width:14px;height:14px}.rs:hover:not(:disabled){color:var(--tx);border-color:var(--ac)}.rs:disabled{opacity:.25;cursor:default}
.modal label.chk{color:var(--tx);font-size:14px;margin:0}
input[type=color]{width:64px;height:36px}

@keyframes cardin{from{opacity:0;transform:translateY(10px) scale(.985)}to{opacity:1;transform:none}}
@keyframes fadein{from{opacity:0}to{opacity:1}}@keyframes fadeout{to{opacity:0}}
@keyframes pop{from{opacity:0;transform:translateY(14px) scale(.96)}to{opacity:1;transform:none}}
@keyframes popout{to{opacity:0;transform:translateY(10px) scale(.97)}}
@keyframes slidein{from{opacity:0;transform:translateX(30px)}to{opacity:1;transform:none}}
@keyframes slideout{to{opacity:0;transform:translateX(30px)}}
@keyframes rowout{to{opacity:0;transform:translateX(24px)}}
@keyframes pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--ac) 55%,transparent)}60%{box-shadow:0 0 0 7px transparent}}
.enter .card{animation:cardin .42s cubic-bezier(.2,.8,.2,1) backwards;animation-delay:calc(var(--i)*35ms)}
.banner,.empty{animation:cardin .35s backwards}
#intake{animation:cardin .3s backwards}.irow{animation:cardin .3s backwards}.irow.out{animation:rowout .25s forwards}
#ov{animation:fadein .18s}#ov .modal{animation:pop .24s cubic-bezier(.2,.8,.2,1)}
#ov.closing{animation:fadeout .17s forwards}#ov.closing .modal{animation:popout .17s forwards}
.t{display:flex;align-items:center;gap:12px;animation:slidein .28s cubic-bezier(.2,.8,.2,1)}.t.out{animation:slideout .22s forwards}
.card{transition:border-color .15s,transform .18s,box-shadow .18s}.card:hover{transform:translateY(-1px);box-shadow:0 10px 26px rgba(0,0,0,.4)}
.card.sel{border-color:var(--ac);box-shadow:0 0 0 1px var(--ac),0 8px 24px rgba(0,0,0,.4)}
.ib,.btn{transition:transform .12s,border-color .15s,filter .15s,background .15s,opacity .15s}
.ib:active:not(:disabled),.btn:active:not(:disabled){transform:scale(.92)}
.ib.hot:not(:disabled){animation:pulse 2.4s infinite}
.ib svg{transition:transform .3s}#bset:hover svg{transform:rotate(70deg)}#bthm:hover svg{transform:rotate(-15deg) scale(1.1)}
#bhist:hover svg{transform:rotate(-50deg)}#bquit:hover svg{transform:scale(1.15)}.busy-spin svg{animation:sp .8s linear infinite}
.top.compact #filters.open{animation:pop .2s}
.side .panel{justify-content:flex-start}#bset{margin-top:auto}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:5px}.chips:empty{display:none}
.chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid var(--bd);background:var(--p2);color:var(--mu)}
.chip.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 50%,var(--bd))}
.chip.acc{color:var(--ac);border-color:color-mix(in srgb,var(--ac) 50%,var(--bd))}
.chip.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 50%,var(--bd))}
.chip.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 50%,var(--bd))}
.ib.push{--c:var(--ac)}.ib.unpack{--c:var(--ok)}
.files{max-height:160px;overflow:auto;padding:8px;background:var(--in);border-radius:8px;border:1px solid var(--bd)}
.keys{display:grid;grid-template-columns:1fr 1fr;gap:6px 18px;margin-top:8px}.krow{display:flex;gap:10px;align-items:center}
kbd{background:var(--p2);border:1px solid var(--bd);border-bottom-width:2px;border-radius:6px;padding:2px 7px;font:12px Consolas,monospace;white-space:nowrap}
@media(prefers-reduced-motion:reduce){.card,.irow,.t,#ov,.modal{animation-duration:.001s!important}}
</style></head><body><div id="bgfx"><div class="blob b1"></div><div class="blob b2"></div><div class="blob b3"></div></div>
<div id="app"><div class="side"><div class="panel"><button class="ib" id="bthm" title="Темы (Ctrl+T)" style="--c:var(--tx)"></button><button class="ib" id="bhist" title="История распаковок (Ctrl+H)" style="--c:var(--tx)"></button><button class="ib" id="bkeys" title="Горячие клавиши (F1)" style="--c:var(--tx)"></button><button class="ib" id="bset" title="Настройки (Ctrl+,)" style="--c:var(--tx)"></button></div></div>
<main>
<div class="panel top"><h1>Проекты</h1>
<input id="q" placeholder="Поиск…" style="width:170px">
<button class="ib" id="bflt" title="Фильтры" style="--c:var(--tx)"></button><div id="filters"><select id="sort"><option value="name">По имени</option><option value="created">По дате создания</option><option value="commit">По последнему коммиту</option></select>
<select id="group"><option value="local">Сначала локальные</option><option value="remote">Сначала только GitHub</option><option value="none">Вперемешку</option></select>
<button class="ib" id="bref" title="Обновить (Ctrl+R)" style="--c:var(--ac)"></button><button class="ib" id="bquit" title="Выйти из приложения (Ctrl+Q)" style="--c:var(--bad)"></button></div></div>
<div id="intake" class="panel"></div>
<div id="list"></div></main></div>
<div id="cm" class="panel"><button id="cmc">Копировать</button></div>
<div id="ov"></div><div id="toast"></div>
<script>
const $=s=>document.querySelector(s);
const I={hist:'<path d="M13 3a9 9 0 0 0-9 9H1l3.89 3.89.07.14L9 12H6c0-3.87 3.13-7 7-7s7 3.13 7 7-3.13 7-7 7c-1.93 0-3.68-.79-4.94-2.06l-1.42 1.42A8.954 8.954 0 0 0 13 21a9 9 0 0 0 0-18zm-1 5v5l4.28 2.54.72-1.21-3.5-2.08V8H12z"/>',kbd:'<path d="M20 5H4c-1.1 0-1.99.9-1.99 2L2 17c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm-9 3h2v2h-2V8zm0 3h2v2h-2v-2zM8 8h2v2H8V8zm0 3h2v2H8v-2zm-1 2H5v-2h2v2zm0-3H5V8h2v2zm9 7H8v-2h8v2zm0-4h-2v-2h2v2zm0-3h-2V8h2v2zm3 3h-2v-2h2v2zm0-3h-2V8h2v2z"/>',pow:'<path d="M13 3h-2v10h2V3zm4.83 2.17l-1.42 1.42C17.99 7.86 19 9.81 19 12c0 3.87-3.13 7-7 7s-7-3.13-7-7c0-2.19 1.01-4.14 2.58-5.42L6.17 5.17C4.23 6.82 3 9.26 3 12c0 4.97 4.03 9 9 9s9-4.03 9-9c0-2.74-1.23-5.18-3.17-6.83z"/>',pal:'<path d="M12 3a9 9 0 0 0 0 18c.83 0 1.5-.67 1.5-1.5 0-.39-.15-.74-.39-1.01-.23-.26-.38-.61-.38-.99 0-.83.67-1.5 1.5-1.5H16c2.76 0 5-2.24 5-5 0-4.42-4.03-8-9-8zm-5.5 9c-.83 0-1.5-.67-1.5-1.5S5.67 9 6.5 9 8 9.67 8 10.5 7.33 12 6.5 12zm3-4C8.67 8 8 7.33 8 6.5S8.67 5 9.5 5s1.5.67 1.5 1.5S10.33 8 9.5 8zm5 0c-.83 0-1.5-.67-1.5-1.5S13.67 5 14.5 5s1.5.67 1.5 1.5S15.33 8 14.5 8zm3 4c-.83 0-1.5-.67-1.5-1.5S16.67 9 17.5 9s1.5.67 1.5 1.5-.67 1.5-1.5 1.5z"/>',play:'<path d="M8 5v14l11-7z"/>',folder:'<path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
gh:'<path d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2c-3.3.7-4-1.6-4-1.6-.6-1.4-1.4-1.8-1.4-1.8-1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.5 1 .1-.8.4-1.3.7-1.6-2.7-.3-5.5-1.3-5.5-5.9 0-1.3.5-2.4 1.2-3.2-.1-.3-.5-1.5.1-3.2 0 0 1-.3 3.3 1.2a11.5 11.5 0 0 1 6 0C17.3 4.7 18.3 5 18.3 5c.7 1.7.3 2.9.1 3.2.8.8 1.2 1.9 1.2 3.2 0 4.6-2.8 5.6-5.5 5.9.4.4.8 1.1.8 2.2v3.3c0 .3.2.7.8.6A12 12 0 0 0 12 .3"/>',
dl:'<path d="M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z"/>',
edit:'<path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>',
flt:'<path d="M10 18h4v-2h-4v2zM3 6v2h18V6H3zm3 7h12v-2H6v2z"/>',
ref:'<path d="M17.65 6.35A7.96 7.96 0 0 0 12 4a8 8 0 1 0 7.73 10h-2.08A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>',
gear:'<path d="M19.14 12.94c.04-.3.06-.61.06-.94s-.02-.64-.07-.94l2.03-1.58a.5.5 0 0 0 .12-.64l-1.92-3.32a.5.5 0 0 0-.59-.22l-2.39.96a7 7 0 0 0-1.62-.94l-.36-2.54A.5.5 0 0 0 13.9 2h-3.84a.5.5 0 0 0-.5.42l-.36 2.54c-.59.24-1.13.56-1.62.94l-2.39-.96a.5.5 0 0 0-.59.22L2.7 8.48a.5.5 0 0 0 .12.64l2.03 1.58c-.05.3-.09.63-.09.94s.02.64.07.94l-2.03 1.58a.5.5 0 0 0-.12.64l1.92 3.32c.12.22.37.29.59.22l2.39-.96c.5.38 1.03.7 1.62.94l.36 2.54c.05.24.26.42.5.42h3.84c.25 0 .46-.18.5-.42l.36-2.54c.59-.24 1.13-.56 1.62-.94l2.39.96c.22.08.47 0 .59-.22l1.92-3.32a.5.5 0 0 0-.12-.64l-2.01-1.58zM12 15.6A3.6 3.6 0 1 1 12 8.4a3.6 3.6 0 0 1 0 7.2z"/>'};
const ic=k=>'<svg viewBox="0 0 24 24" fill="currentColor">'+I[k]+'</svg>';
$('#bset').innerHTML=ic('gear');$('#bthm').innerHTML=ic('pal');$('#bhist').innerHTML=ic('hist');$('#bkeys').innerHTML=ic('kbd');$('#bquit').innerHTML=ic('pow');$('#bflt').innerHTML=ic('flt');$('#bref').innerHTML=ic('ref');
async function api(p,b){const o=b===undefined?{}:{method:'POST',headers:{'X-HQ':'1','Content-Type':'application/json'},body:JSON.stringify(b)};
const r=await fetch(p,o);return r.json()}
let TH=/*T0*/null;
const hx=h=>[1,3,5].map(i=>parseInt(h.substr(i,2),16));
const rh=a=>'#'+a.map(v=>Math.round(Math.max(0,Math.min(255,v))).toString(16).padStart(2,'0')).join('');
const mix=(a,b,t)=>{const x=hx(a),y=hx(b);return rh(x.map((v,i)=>v+(y[i]-v)*t))};
const lum=h=>{const [r,g,b]=hx(h).map(v=>{v/=255;return v<=.03928?v/12.92:Math.pow((v+.055)/1.055,2.4)});return .2126*r+.7152*g+.0722*b};
const cr=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)};
const LT='#eef2fb',DK='#12161f';
const autoText=s=>cr(s,LT)>=cr(s,DK)?LT:DK;
const PRESETS=[
{name:'Синяя ночь',mode:'gradient',c1:'#0b1020',c2:'#1c2c5c',panel:'#141b2d',accent:'#4d7cff',speed:30,size:50,glass:false},
{name:'Океан',mode:'anim',c1:'#06141f',c2:'#0e6f8f',panel:'#0f2230',accent:'#29c7e6',speed:25,size:60,glass:true},
{name:'Графит',mode:'solid',c1:'#141416',c2:'#2a2a32',panel:'#1d1d21',accent:'#9aa5ff',speed:20,size:40,glass:false},
{name:'Изумруд',mode:'gradient',c1:'#08140f',c2:'#14503a',panel:'#10201a',accent:'#2fd08a',speed:30,size:50,glass:false},
{name:'Закат',mode:'anim',c1:'#150c1c',c2:'#7a2a55',panel:'#231428',accent:'#ff7a59',speed:30,size:55,glass:true},
{name:'Светлая',mode:'gradient',c1:'#eef2fb',c2:'#d2dffb',panel:'#ffffff',accent:'#3b6cf5',speed:20,size:50,glass:false}];
let capT,thT;
function caption(bg,fg,bd,dark){clearTimeout(capT);capT=setTimeout(()=>{try{if(window.pywebview&&pywebview.api&&pywebview.api.caption)pywebview.api.caption(bg,fg,bd,dark)}catch(e){}},200)}
const surface=T=>T.glass?mix(T.panel,mix(T.c1,T.c2,.5),.4):T.panel;
const curText=T=>T.text_auto?autoText(surface(T)):T.text;
function applyTheme(T){const R=document.documentElement,st=R.style,set=(k,v)=>st.setProperty(k,v);
const surf=surface(T),tx=curText(T),dark=lum(surf)<.42;
set('--bg',T.c1);set('--p',T.panel);set('--p2',mix(T.panel,tx,.07));set('--bd',mix(T.panel,tx,.17));
set('--tx',tx);set('--mu',mix(tx,T.panel,.42));set('--ac',T.accent);set('--acx',lum(T.accent)>.45?'#10131a':'#ffffff');
set('--in',dark?mix(T.panel,'#000000',.3):mix(T.panel,'#000000',.05));
set('--ok',dark?'#3ddc84':'#1b9a58');set('--warn',dark?'#f5b942':'#b7791f');set('--bad',dark?'#ff6b6b':'#d03a3a');
set('--g1',T.c1);set('--g2',T.mode==='gradient'?T.c2:T.c1);set('--bc',T.c2);set('--bc2',mix(T.c2,T.c1,.4));
set('--dur',String(Math.round(150-T.speed*1.3)));set('--bs',(30+T.size*.55)+'vmax');
R.classList.toggle('fx-anim',T.mode==='anim');R.classList.toggle('glass',!!T.glass);st.colorScheme=dark?'dark':'light';
caption(T.c1,tx,mix(T.panel,tx,.17),dark)}
const saveTheme=()=>{clearTimeout(thT);thT=setTimeout(()=>api('/api/settings',{theme:TH}),500)};
document.documentElement.classList.add('notr');applyTheme(TH);
requestAnimationFrame(()=>requestAnimationFrame(()=>document.documentElement.classList.remove('notr')));
window.addEventListener('pywebviewready',()=>applyTheme(TH));
document.addEventListener('visibilitychange',()=>document.documentElement.classList.toggle('paused',document.hidden));
const RI='<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12.5 8c-2.65 0-5.05.99-6.9 2.6L2 7v9h9l-3.62-3.62c1.39-1.16 3.16-1.88 5.12-1.88 3.54 0 6.55 2.31 7.6 5.5l2.37-.78C21.08 11.03 17.15 8 12.5 8z"/></svg>';
const baseOf=T=>PRESETS.find(p=>p.name===T.base)||PRESETS.find(p=>p.name===T.preset)||PRESETS[0];
const TKEYS=['mode','c1','c2','panel','accent','speed','size','glass'];
const isDef=k=>{const B=baseOf(TH);return k==='text'?TH.text_auto:TH[k]===B[k]};
function themeModal(){const g=id=>document.getElementById(id);
const sw=p=>`background:linear-gradient(135deg,${p.c1},${p.c2});border-color:${p.accent}`;
const rs=(k,t)=>`<button class="rs" data-r="${k}" title="${t}">${RI}</button>`;
modal(`<h2 style="text-align:center">Темы</h2>
<div class="sec">Готовые наборы</div>
<div class="presets">${PRESETS.map((p,i)=>`<button class="pre" data-p="${i}"><span class="sw" style="${sw(p)}"><i style="background:${p.panel}"></i><b style="background:${p.accent}"></b></span><span>${esc(p.name)}</span></button>`).join('')}</div>
<div class="sec">Фон</div>
<div class="crow"><div class="seg" id="tm" style="flex:1"><button data-m="solid">Монотонный</button><button data-m="gradient">Градиент</button><button data-m="anim">Анимация</button></div>${rs('mode','Сбросить вид фона')}</div>
<div class="crows"><div class="sc"><input type="color" id="c1">${rs('c1','Сбросить цвет')}</div>
<div class="hcoll" id="k2"><div><div class="sc"><input type="color" id="c2">${rs('c2','Сбросить цвет')}</div></div></div></div>
<div class="coll" id="kA"><div><div class="crow"><span>Скорость</span><span class="trow"><input type="range" id="sp" min="0" max="100" style="width:180px">${rs('speed','Сбросить скорость')}</span></div>
<div class="crow"><span>Размер пятен</span><span class="trow"><input type="range" id="sz" min="0" max="100" style="width:180px">${rs('size','Сбросить размер')}</span></div></div></div>
<div class="sec">Интерфейс</div>
<div class="crow"><span>Цвет панелей</span><span class="trow"><input type="color" id="cp">${rs('panel','Сбросить цвет панелей')}</span></div>
<div class="crow"><span>Акцентный цвет</span><span class="trow"><input type="color" id="ca">${rs('accent','Сбросить акцентный цвет')}</span></div>
<div class="crow"><span>Цвет текста</span><span class="trow"><label class="chk"><input type="checkbox" id="ta"> Авто</label><input type="color" id="ct">${rs('text','Вернуть автоподбор')}</span></div>
<p class="muted" id="ci"></p>
<div class="sec">Эффекты</div>
<div class="crow"><label class="chk"><input type="checkbox" id="gl"> Эффект стекла (полупрозрачные панели с размытием)</label>${rs('glass','Сбросить эффект стекла')}</div>
<p class="muted">Красивее всего с градиентом или анимацией, но немного нагружает видеокарту.</p>
<div class="foot"><button class="btn" id="tr">Сбросить всё к набору</button><button class="btn primary" id="td">Готово</button></div>`);
const sync=()=>{const m=TH.mode,tx=curText(TH),r=cr(tx,surface(TH));
document.querySelectorAll('#tm button').forEach(b=>b.classList.toggle('on',b.dataset.m===m));
document.querySelectorAll('.pre').forEach(b=>b.classList.toggle('on',PRESETS[b.dataset.p].name===TH.preset));
g('c1').title=m==='solid'?'Цвет фона':m==='gradient'?'Цвет 1':'Основной цвет';
g('c2').title=m==='gradient'?'Цвет 2':'Цвет пятен';
g('k2').classList.toggle('open',m!=='solid');g('kA').classList.toggle('open',m==='anim');
g('c1').value=TH.c1;g('c2').value=TH.c2;g('cp').value=TH.panel;g('ca').value=TH.accent;g('ct').value=tx;
g('ta').checked=TH.text_auto;g('gl').checked=TH.glass;g('sp').value=TH.speed;g('sz').value=TH.size;
document.querySelectorAll('[data-r]').forEach(b=>b.disabled=isDef(b.dataset.r));
g('ci').textContent='Контраст текста с панелями: '+r.toFixed(1)+':1 — '+(r>=7?'отлично':r>=4.5?'хорошо':r>=3?'слабо':'плохо читается')+(TH.text_auto?'. Цвет подбирается автоматически.':'. Цвет выбран вручную.')};
const upd=p=>{Object.assign(TH,p);const B=baseOf(TH);TH.preset=(TKEYS.every(k=>TH[k]===B[k])&&TH.text_auto)?B.name:'Своя';applyTheme(TH);sync();saveTheme()};
const pick=i=>{const p=PRESETS[i];Object.assign(TH,{mode:p.mode,c1:p.c1,c2:p.c2,panel:p.panel,accent:p.accent,speed:p.speed,size:p.size,glass:p.glass,text_auto:true,preset:p.name,base:p.name});applyTheme(TH);sync();saveTheme()};
document.querySelectorAll('.pre').forEach(b=>b.onclick=()=>pick(+b.dataset.p));
document.querySelectorAll('[data-r]').forEach(b=>b.onclick=()=>{const k=b.dataset.r,B=baseOf(TH);upd(k==='text'?{text_auto:true}:{[k]:B[k]})});
document.querySelectorAll('#tm button').forEach(b=>b.onclick=()=>upd({mode:b.dataset.m}));
g('c1').oninput=e=>upd({c1:e.target.value});g('c2').oninput=e=>upd({c2:e.target.value});
g('cp').oninput=e=>upd({panel:e.target.value});g('ca').oninput=e=>upd({accent:e.target.value});
g('ct').oninput=e=>upd({text:e.target.value,text_auto:false});
g('ta').onchange=e=>upd(e.target.checked?{text_auto:true}:{text_auto:false,text:curText(TH)});
g('sp').oninput=e=>upd({speed:+e.target.value});g('sz').oninput=e=>upd({size:+e.target.value});
g('gl').onchange=e=>upd({glass:e.target.checked});
g('tr').onclick=()=>pick(PRESETS.indexOf(baseOf(TH)));g('td').onclick=closeM;sync()}
$('#bthm').onclick=themeModal;
let S={},D={items:[]},Q='',timer=null;
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let AC=null;
function tone(f,t,d,type,v,f2){const o=AC.createOscillator(),g=AC.createGain(),n=AC.currentTime+t;o.type=type||'sine';o.frequency.setValueAtTime(f,n);
if(f2)o.frequency.exponentialRampToValueAtTime(f2,n+d);g.gain.setValueAtTime(.0001,n);g.gain.exponentialRampToValueAtTime(v||.1,n+.01);
g.gain.exponentialRampToValueAtTime(.0001,n+d);o.connect(g);g.connect(AC.destination);o.start(n);o.stop(n+d+.02)}
const SND={tap:[[740,0,.045,'sine',.06]],pop:[[880,0,.05,'triangle',.05]],ok:[[660,0,.09],[880,.09,.16]],err:[[200,0,.14,'square',.04],[160,.14,.2,'square',.04]],
open:[[420,0,.14,'sine',.07,700]],close:[[700,0,.12,'sine',.06,420]],launch:[[523,0,.08],[659,.07,.08],[784,.14,.2]],undo:[[784,0,.08],[659,.08,.08],[523,.16,.16]]};
function snd(k){if(!S||!S.sound)return;try{AC=AC||new(window.AudioContext||window.webkitAudioContext)();if(AC.state==='suspended')AC.resume();
(SND[k]||[]).forEach(a=>tone(a[0],a[1],a[2],a[3],a[4],a[5]))}catch(e){}}
document.addEventListener('click',e=>{const b=e.target.closest('button');if(b&&!b.disabled&&!b.classList.contains('pre'))snd('tap')},true);
function toast(m,bad,act,quiet){const e=document.createElement('div');e.className='t'+(bad?' bad':'');
const s=document.createElement('span');s.textContent=m;e.appendChild(s);
if(act){const b=document.createElement('button');b.className='btn';b.textContent=act.label;b.onclick=()=>{e.remove();act.fn()};e.appendChild(b)}
$('#toast').appendChild(e);if(!quiet)snd(bad?'err':'ok');setTimeout(()=>{e.classList.add('out');setTimeout(()=>e.remove(),250)},act?9000:4200)}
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
let SELK='',ANIM=true,VIS=[];
const UNP='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4h18v4H3z"/><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8"/><path d="M12 17v-6M9 14l3-3 3 3"/></svg>';
const PSH='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5"/><path d="M5 20h14"/></svg>';
function chips(it){if(!it.local||!it.has_git)return'';let h='';
if(it.dirty)h+=`<span class="chip warn" title="Несохранённых изменений: ${it.dirty}">● ${it.dirty}</span>`;
if(it.ahead)h+=`<span class="chip acc" title="Коммитов, не отправленных на GitHub: ${it.ahead}">↑ ${it.ahead}</span>`;
if(it.behind)h+=`<span class="chip bad" title="На GitHub есть коммиты, которых нет у вас: ${it.behind}">↓ ${it.behind}</span>`;
if(!it.url)h+='<span class="chip" title="У проекта нет репозитория на GitHub">без GitHub</span>';
else if(!it.upstream)h+='<span class="chip warn" title="Ветка ещё не отправлена на GitHub">ветка не отправлена</span>';
else if(!it.dirty&&!it.ahead&&!it.behind)h+='<span class="chip ok" title="Локальная копия совпадает с GitHub">✓ синхронизирован</span>';
return h}
function card(it,i){let s1=it.msg?esc(it.msg):'';
let s2=[];if(it.commit_date)s2.push((it.local||it.commit_known?'коммит ':'обновлён ')+rel(it.commit_date)+' ('+abs(it.commit_date)+')');
if(it.created)s2.push('создан '+abs(it.created));
const k=esc(key(it));let b='';
if(it.local){const t=it.run?'Запустить: '+it.run.label+(it.run_manual?' (выбрано вручную)':' (авто)')+' [Enter]':'Файл запуска не найден — задайте его карандашом';
const can=it.has_git&&it.url,need=it.dirty||it.ahead||!it.upstream;
const pt=!can?'Нет репозитория на GitHub':need?'Коммит и отправка на GitHub [P]':'Нечего отправлять';
b+=`<button class="ib edit" data-a="edit" data-k="${k}" title="Выбрать файл запуска [E]">${ic('edit')}</button>`;
b+=`<button class="ib play" data-a="play" data-k="${k}" title="${esc(t)}" ${it.run?'':'disabled'}>${ic('play')}</button>`;
b+=`<button class="ib folder" data-a="folder" data-k="${k}" title="Открыть папку [O]">${ic('folder')}</button>`;
b+=`<button class="ib push ${it.dirty||it.ahead?'hot':''}" data-a="push" data-k="${k}" title="${pt}" ${can&&need?'':'disabled'}>${PSH}</button>`;
b+=`<button class="ib gh" data-a="gh" data-k="${k}" title="${it.url?'Открыть на GitHub [G]':'Нет репозитория на GitHub'}" ${it.url?'':'disabled'}>${ic('gh')}</button>`}
else{b+=`<button class="ib gh" data-a="gh" data-k="${k}" title="Открыть на GitHub [G]">${ic('gh')}</button>`;
b+=`<button class="ib dl" data-a="clone" data-k="${k}" title="Клонировать в папку проектов" ${it.cloning?'disabled':''}>${it.cloning?'<span class="spin">'+ic('ref')+'</span>':ic('dl')}</button>`}
return `<div class="panel card ${it.local?'':'remote'} ${key(it)===SELK?'sel':''}" data-k="${k}" style="--i:${Math.min(i,16)}"><div class="info"><div class="name">${esc(it.name)}</div>
<div class="sub">${s1||'&nbsp;'}</div><div class="sub">${esc(s2.join(' · '))}</div><div class="chips">${chips(it)}</div></div><div class="acts">${b}</div></div>`}
function setSel(k,scroll){SELK=k;document.querySelectorAll('.card').forEach(c=>c.classList.toggle('sel',c.dataset.k===k));
if(scroll){const e=document.querySelector('.card.sel');if(e)e.scrollIntoView({block:'nearest',behavior:'smooth'})}}
function render(){$('#sort').value=S.sort_by;$('#group').value=S.group;let h='';
if(!S.git_found)h+='<div class="panel banner">Git не найден: не будут видны коммиты и клонирование. Установите Git for Windows или GitHub Desktop.</div>';
if(D.error)h+=`<div class="panel banner err">${esc(D.error)}</div>`;
if(D.gh_error)h+=`<div class="panel banner err">${esc(D.gh_error)}</div>`;
const a=sorted();VIS=a;
if(!S.root&&!a.length)h+='<div class="panel empty">Укажите папку с проектами в настройках (шестерёнка слева).</div>';
else if(!a.length)h+='<div class="panel empty">Проекты не найдены.</div>';
h+=a.map(card).join('');const L=$('#list');L.classList.toggle('enter',ANIM);ANIM=false;L.innerHTML=h;
clearTimeout(timer);if(D.cloning)timer=setTimeout(()=>load(false),3000)}
async function load(refresh){if(refresh)ANIM=true;$('#list').classList.add('busy');$('#bref').classList.add('busy-spin');
try{[D,S]=await Promise.all([api('/api/projects'+(refresh?'?refresh=1':'')),api('/api/settings')])}
catch(e){toast('Нет связи с сервером',1);$('#list').classList.remove('busy');$('#bref').classList.remove('busy-spin');return}
(D.notices||[]).forEach(n=>toast(n,1));$('#list').classList.remove('busy');$('#bref').classList.remove('busy-spin');render();fit()}
function modal(h){const o=$('#ov');o.classList.remove('closing');o.innerHTML='<div class="panel modal">'+h+'</div>';o.style.display='grid';snd('open');
o.onmousedown=e=>{if(e.target===o)closeM()};return o}
function closeM(){const o=$('#ov');if(o.style.display!=='grid'||o.classList.contains('closing'))return;snd('close');o.classList.add('closing');
setTimeout(()=>{if(o.classList.contains('closing')){o.style.display='none';o.innerHTML='';o.classList.remove('closing')}},170)}
$('#list').addEventListener('click',e=>{const cd=e.target.closest('.card');if(cd)setSel(cd.dataset.k);
const b=e.target.closest('[data-a]');if(!b||b.disabled)return;const it=D.items.find(x=>key(x)===b.dataset.k);if(it)doAct(b.dataset.a,it)});
async function doAct(a,it){
if(a==='gh')api('/api/openurl',{url:it.url});
else if(a==='play'){const r=await api('/api/launch',{name:it.name});toast(r.msg||'Готово',!r.ok,null,r.ok);if(r.ok)snd('launch')}
else if(a==='folder'){const r=await api('/api/folder',{name:it.name});if(!r.ok)toast(r.msg,1)}
else if(a==='clone'){const r=await api('/api/clone',{name:it.name,url:it.clone_url});toast(r.msg,!r.ok);if(r.ok)load(false)}
else if(a==='push')gitModal(it);
else if(a==='edit')runModal(it)}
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
<label>Папка загрузок (откуда брать архивы)</label><div class="row"><input id="sd" value="${esc(S.downloads)}"><button class="btn" id="sdb">Обзор…</button></div>
<label class="chk"><input type="checkbox" id="si" ${S.intake?'checked':''}> Следить за папкой загрузок</label>
<label class="chk"><input type="checkbox" id="sa" ${S.intake_all?'checked':''}> Показывать архивы, для которых не найден проект</label>
<label>После распаковки архив</label><select id="saa"><option value="trash">отправлять в корзину</option><option value="folder">перемещать в папку</option><option value="keep">оставлять на месте</option></select>
<div class="row" id="sadr"><input id="sad" value="${esc(S.archive_dir)}" placeholder="Папка для архивов (пусто — «.hq_archives» в папке проектов)"><button class="btn" id="sadb">Обзор…</button></div>
<p class="muted">Корзина: архив можно достать оттуда вручную, при откате он сам не вернётся. Папка или «оставлять»: откат вернёт архив на место.</p>
<label class="chk"><input type="checkbox" id="sfs" ${S.fullscreen?'checked':''}> Полноэкранный режим (F11, запоминается между запусками)</label>
<label class="chk"><input type="checkbox" id="sn" ${S.sound?'checked':''}> Звуки интерфейса</label>
<p class="muted">Данные хранятся в файле: ${esc(S.data_file)}. Не публикуйте его — там лежит токен.</p>
<div class="foot"><button class="btn" id="sx">Отмена</button><button class="btn primary" id="ss">Сохранить</button></div>`);
$('#sb').onclick=async()=>{const r=await api('/api/pick',{kind:'dir',initial:$('#sr').value});if(r.path)$('#sr').value=r.path};
$('#sx').onclick=closeM;
$('#saa').value=S.archive_after;const avis=()=>$('#sadr').style.display=$('#saa').value==='folder'?'flex':'none';avis();$('#saa').onchange=avis;
$('#sadb').onclick=async()=>{const r=await api('/api/pick',{kind:'dir',initial:$('#sad').value});if(r.path)$('#sad').value=r.path};
$('#sdb').onclick=async()=>{const r=await api('/api/pick',{kind:'dir',initial:$('#sd').value});if(r.path)$('#sd').value=r.path};
$('#ss').onclick=async()=>{const pw=!!(window.pywebview&&pywebview.api&&pywebview.api.set_fullscreen),fsw=$('#sfs').checked;
const body={root:$('#sr').value,github_user:$('#su').value,token:$('#st').value,
clear_token:!!($('#sc')&&$('#sc').checked),show_forks:$('#sf').checked,downloads:$('#sd').value,intake:$('#si').checked,intake_all:$('#sa').checked,sound:$('#sn').checked,archive_after:$('#saa').value,archive_dir:$('#sad').value};
if(!pw)body.fullscreen=fsw;await api('/api/settings',body);
if(pw)await pywebview.api.set_fullscreen(fsw);closeM();load(true);INs='';loadIntake()}};
$('#bref').onclick=()=>load(true);
$('#bflt').onclick=()=>$('#filters').classList.toggle('open');
document.addEventListener('click',e=>{if(!e.target.closest('#filters,#bflt'))$('#filters').classList.remove('open')});
setInterval(()=>fetch('/api/ping').catch(()=>{}),15000);
function fit(){const t=$('.top');t.classList.remove('compact');t.classList.add('measure');
const cs=getComputedStyle(t),gap=parseFloat(cs.columnGap)||10;
const els=[...t.children].flatMap(e=>e.id==='filters'?[...e.children]:[e]).filter(e=>getComputedStyle(e).display!=='none');
const need=els.reduce((s,e)=>s+e.getBoundingClientRect().width,0)+gap*(els.length-1)+parseFloat(cs.paddingLeft)+parseFloat(cs.paddingRight);
const over=need>t.clientWidth-6;t.classList.remove('measure');t.classList.toggle('compact',over);if(!over)$('#filters').classList.remove('open')}
window.addEventListener('resize',fit);fit();if(document.fonts&&document.fonts.ready)document.fonts.ready.then(fit);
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
$('#sort').onchange=async e=>{await api('/api/settings',{sort_by:e.target.value});S.sort_by=e.target.value;ANIM=true;render()};
$('#group').onchange=async e=>{await api('/api/settings',{group:e.target.value});S.group=e.target.value;ANIM=true;render()};

let IN={items:[],projects:[],enabled:false},INs='',SEL={};
const fmtSize=b=>b>=1048576?(b/1048576).toFixed(1)+' МБ':Math.max(1,Math.round(b/1024))+' КБ';
async function loadIntake(){let d;try{d=await api('/api/intake')}catch(e){return}
const s=JSON.stringify(d);if(s===INs)return;INs=s;IN=d;renderIntake()}
function renderIntake(){const box=$('#intake'),a=IN.items||[];
if(!IN.enabled||!a.length){box.style.display='none';box.innerHTML='';return}
box.style.display='block';
const opts=sel=>'<option value="">— выберите проект —</option>'+IN.projects.map(p=>`<option value="${esc(p)}" ${p===sel?'selected':''}>${esc(p)}</option>`).join('');
box.innerHTML='<div class="ihead">Новые архивы</div>'+a.map(it=>{const sel=SEL[it.id]!==undefined?SEL[it.id]:it.suggest;
return `<div class="irow" data-id="${esc(it.id)}"><div class="iinfo"><div class="name">${esc(it.name)}</div>
<div class="sub">${fmtSize(it.size)} · ${rel(it.mtime)}${it.reason?' · '+esc(it.reason):''}</div></div>
<select class="isel" ${it.moved?'disabled':''}>${opts(sel)}</select>
<div class="acts"><button class="ib unpack" data-i="extract" title="Разархивировать в проект (архив после этого уберётся)" ${sel?'':'disabled'}>${UNP}</button>
${it.moved?'':`<button class="btn mv" data-i="move" ${sel?'':'disabled'}>Перенести в папку</button>`}
<button class="ib rm" data-i="rm" title="Больше не показывать этот архив как проект"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M5 11h14v2H5z"/></svg></button></div></div>`}).join('')}
$('#intake').addEventListener('change',e=>{const r=e.target.closest('.irow');if(!r||!e.target.classList.contains('isel'))return;
SEL[r.dataset.id]=e.target.value;r.querySelectorAll('[data-i=move],[data-i=extract]').forEach(b=>b.disabled=!e.target.value)});
async function undoOp(id){const r=await api('/api/undo',{id});toast(r.msg,!r.ok,null,r.ok);if(r.ok)snd('undo');INs='';loadIntake();load(false)}
$('#intake').addEventListener('click',async e=>{const b=e.target.closest('[data-i]');if(!b||b.disabled)return;
const r=b.closest('.irow'),it=IN.items.find(x=>x.id===r.dataset.id),proj=r.querySelector('.isel').value,k=b.dataset.i;
if(k==='rm'){r.classList.add('out');await api('/api/intake_dismiss',{path:it.path});setTimeout(()=>{INs='';loadIntake()},260);return}
if(k==='move'){const x=await api('/api/intake_move',{path:it.path,project:proj});toast(x.msg,!x.ok);INs='';loadIntake();return}
const p=await api('/api/intake_preview',{path:it.path,project:proj});if(!p.ok){toast(p.msg,1);return}
let w='';if(p.has_git&&p.dirty)w=`<p class="muted" style="color:var(--warn)">В проекте есть несохранённые изменения (${p.dirty}). Лучше сначала закоммитить их.</p>`;
modal(`<h2>Разархивировать в «${esc(proj)}»?</h2><div class="mono">${esc(it.name)}</div>
<p class="muted">Новых файлов: ${p.new}. Будет заменено: ${p.changed}. Без изменений: ${p.same}.${p.skipped?' Пропущено: '+p.skipped+'.':''}${p.strip?' Внешняя папка «'+esc(p.strip)+'» будет пропущена.':''}</p>
${p.changed_names.length?'<div class="mono">Заменятся: '+p.changed_names.map(esc).join(', ')+(p.changed>p.changed_names.length?' …':'')+'</div>':''}${w}
<label class="chk"><input type="checkbox" id="xb" checked> Сохранить копии заменяемых файлов</label>
<p class="muted">После распаковки архив убирается из «Загрузок». Всё можно откатить в течение 14 дней (кнопка «История» слева).</p>
<div class="foot"><button class="btn" id="xc">Отмена</button><button class="btn primary" id="xo">Распаковать</button></div>`);
$('#xc').onclick=closeM;
$('#xo').onclick=async()=>{const bk=$('#xb').checked;closeM();r.classList.add('out');const x=await api('/api/intake_extract',{path:it.path,project:proj,backup:bk});
toast(x.msg,!x.ok,x.ok?{label:'Откатить',fn:()=>undoOp(x.op)}:null);INs='';loadIntake();load(false)}});
setInterval(loadIntake,8000);window.addEventListener('focus',loadIntake);

async function gitModal(it,fetchFirst){const st=await api('/api/git_status',{name:it.name,fetch:!!fetchFirst});if(!st.ok){toast(st.msg,1);return}
const fl=st.files.map(l=>`<div>${esc(l)}</div>`).join('');
const rk=st.risky.length?`<div class="panel banner err">Отправка заблокирована: в изменениях есть секреты.<br>${st.risky.map(r=>esc(r[0]+' — '+r[1])).join('<br>')}<br>Добавьте эти файлы в .gitignore или уберите ключи.</div>`:'';
modal(`<h2 style="text-align:center">Коммит и отправка: ${esc(it.name)}</h2>
<p class="muted">Ветка <b>${esc(st.branch)}</b>${st.upstream?'':' (ещё не на GitHub)'} · не отправлено: ${st.ahead} · на GitHub новее: ${st.behind}</p>
${st.behind?'<p class="muted" style="color:var(--warn)">На GitHub есть новые коммиты. Отправка может быть отклонена — сначала получите их (Fetch/Pull в GitHub Desktop).</p>':''}
${st.total?`<label>Изменённые файлы (${st.total})</label><div class="mono files">${fl}${st.total>st.files.length?'<div>…</div>':''}</div>`:'<p class="muted">Новых изменений нет — будут отправлены готовые коммиты.</p>'}
${rk}
<label>Сообщение коммита</label><input id="gm" value="${esc(st.suggest)}" ${st.total?'':'disabled'}>
<label class="chk"><input type="checkbox" id="gp" checked> Сразу отправить на GitHub (push)</label>
${S.has_token?'':'<p class="muted">Токен не задан — отправка пойдёт через учётные данные Git. Если не получится, добавьте токен с правом Contents: Read and write.</p>'}
<div class="foot"><button class="btn" id="gf">Проверить GitHub</button><button class="btn" id="gc">Отмена</button><button class="btn primary" id="go" ${st.risky.length?'disabled':''}>Закоммитить и отправить</button></div>`);
$('#gc').onclick=closeM;$('#gf').onclick=()=>{closeM();gitModal(it,true)};
const go=async()=>{const bt=$('#go');if(bt.disabled)return;bt.disabled=true;bt.textContent='Работаю…';
const x=await api('/api/git_commit',{name:it.name,msg:$('#gm').value,push:$('#gp').checked});closeM();toast(x.msg,!x.ok);load(false)};
$('#go').onclick=go;$('#gm').onkeydown=e=>{if(e.key==='Enter')go()}}
async function histModal(){const d=await api('/api/ops');
const rows=d.items.length?d.items.map(o=>`<div class="irow"><div class="iinfo"><div class="name">${esc(o.archive)}</div><div class="sub">в «${esc(o.project)}» · ${rel(o.ts)} · добавлено ${o.added}, заменено ${o.replaced}</div></div><button class="btn" data-u="${esc(o.id)}">Откатить</button></div>`).join(''):'<p class="muted">Пока нет распаковок, которые можно откатить.</p>';
modal(`<h2 style="text-align:center">История распаковок</h2><div style="max-height:50vh;overflow:auto">${rows}</div>
<p class="muted">Откат удаляет добавленные файлы, возвращает заменённые из копий и возвращает архив на место. Файлы, изменённые после распаковки, не затрагиваются. Копии хранятся 14 дней.</p>
<div class="foot"><button class="btn primary" id="hx">Закрыть</button></div>`);
$('#hx').onclick=closeM;document.querySelectorAll('[data-u]').forEach(b=>b.onclick=()=>{closeM();undoOp(b.dataset.u)})}
const HK=[['Ctrl+K или /','Поиск'],['↑ ↓','Выбор проекта'],['Enter','Запустить выбранный'],['O','Открыть папку'],['G','Открыть на GitHub'],['P','Коммит и отправка'],['E','Файл запуска'],['Ctrl+U','Разархивировать первый архив'],['Ctrl+R / F5','Обновить'],['Ctrl+T','Темы'],['Ctrl+H','История распаковок'],['Ctrl+,','Настройки'],['Ctrl+1 / 2 / 3','Сортировка: имя / создание / коммит'],['Ctrl+G','Порядок групп'],['F1 или ?','Эта подсказка'],['F11','Полный экран'],['Ctrl+Q','Выйти из приложения'],['Esc','Закрыть окно / очистить поиск']];
function keysModal(){modal(`<h2 style="text-align:center">Горячие клавиши</h2><div class="keys">${HK.map(h=>`<div class="krow"><kbd>${esc(h[0])}</kbd><span>${esc(h[1])}</span></div>`).join('')}</div>
<p class="muted">Клавиши работают независимо от раскладки.</p><div class="foot"><button class="btn primary" id="kx">Закрыть</button></div>`);$('#kx').onclick=closeM}
async function toggleFull(){if(!window.pywebview||!pywebview.api)return;const r=await pywebview.api.fullscreen();S.fullscreen=!!r;const cb=document.getElementById('sfs');if(cb)cb.checked=!!r}
function doQuit(){document.body.style.transition='opacity .2s';document.body.style.opacity=0;api('/api/quit',{})}
function quitApp(){if(D.cloning){modal(`<h2>Выйти из приложения?</h2><p class="muted">Сейчас идёт клонирование — оно прервётся.</p><div class="foot"><button class="btn" id="qc">Отмена</button><button class="btn primary" id="qo">Выйти</button></div>`);$('#qc').onclick=closeM;$('#qo').onclick=doQuit;return}doQuit()}
function setSort(v){S.sort_by=v;api('/api/settings',{sort_by:v});ANIM=true;render()}
function cycleGroup(){const o=['local','remote','none'],n=o[(o.indexOf(S.group)+1)%3];S.group=n;api('/api/settings',{group:n});ANIM=true;render();
toast('Порядок: '+({local:'сначала локальные',remote:'сначала только GitHub',none:'вперемешку'})[n],0,null,1)}
$('#bquit').onclick=quitApp;$('#bhist').onclick=histModal;$('#bkeys').onclick=keysModal;
const inField=t=>t&&['INPUT','SELECT','TEXTAREA'].includes(t.tagName);
document.addEventListener('keydown',e=>{const c=e.code,ctrl=e.ctrlKey||e.metaKey,t=e.target;
const mo=$('#ov').style.display==='grid'&&!$('#ov').classList.contains('closing');
if(c==='Escape'){if(mo)closeM();else if(t&&t.id==='q'){t.value='';Q='';render();t.blur()}else $('#filters').classList.remove('open');return}
if(c==='F11'){if(window.pywebview){e.preventDefault();toggleFull()}return}
if(c==='F5'||(ctrl&&c==='KeyR')){e.preventDefault();load(true);return}
if(c==='F1'){e.preventDefault();keysModal();return}
if(ctrl&&!e.shiftKey&&!e.altKey){const m={KeyK:()=>{if(mo)closeM();$('#q').focus();$('#q').select()},KeyT:themeModal,KeyH:histModal,Comma:()=>$('#bset').click(),KeyQ:quitApp,
KeyU:()=>{const r=document.querySelector('#intake [data-i=extract]:not(:disabled)');if(r)r.click()},KeyG:cycleGroup,Digit1:()=>setSort('name'),Digit2:()=>setSort('created'),Digit3:()=>setSort('commit')};
if(m[c]){e.preventDefault();if(mo&&c!=='KeyK'&&c!=='KeyQ')return;m[c]()}return}
if(mo||ctrl||e.altKey||inField(t)||(t&&t.tagName==='BUTTON'&&c==='Enter'))return;
if(c==='Slash'){e.preventDefault();if(e.shiftKey)keysModal();else $('#q').focus();return}
if(c==='ArrowDown'||c==='ArrowUp'){e.preventDefault();let i=VIS.findIndex(x=>key(x)===SELK);
i=c==='ArrowDown'?Math.min(VIS.length-1,i+1):Math.max(0,i<0?0:i-1);if(VIS[i]){setSel(key(VIS[i]),true);snd('pop')}return}
const sel=VIS.find(x=>key(x)===SELK);if(!sel)return;
if(c==='Enter'&&sel.local&&sel.run)doAct('play',sel);else if(c==='KeyO'&&sel.local)doAct('folder',sel);
else if(c==='KeyG'&&sel.url)doAct('gh',sel);else if(c==='KeyP'&&sel.local&&sel.has_git&&sel.url)doAct('push',sel);
else if(c==='KeyE'&&sel.local)doAct('edit',sel)});
load(false).then(()=>{if(!S.root)$('#bset').click()});loadIntake();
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
                return self.out(PAGE.replace("/*T0*/null", json.dumps(load()["theme"], ensure_ascii=False)), "text/html")
            if u.path == "/api/projects":
                return self.out(build("refresh=1" in u.query))
            if u.path == "/api/settings":
                return self.out(public_settings())
            if u.path == "/api/intake":
                return self.out(intake(load()))
            if u.path == "/api/ops":
                return self.out(a_ops())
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


TITLE = "HQ - штаб проектов"


def cref(h):
    return (int(h[5:7], 16) << 16) | (int(h[3:5], 16) << 8) | int(h[1:3], 16)


def style_titlebar(title, bg="#0b1020", fg="#b8c2dc", bd="#27324d", dark=True):
    if not IS_WIN:
        return
    try:
        import ctypes
        from ctypes import byref, c_int, c_void_p
        u32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
        u32.FindWindowW.restype = c_void_p
        u32.FindWindowW.argtypes = [c_void_p, ctypes.c_wchar_p]
        dwm.DwmSetWindowAttribute.argtypes = [c_void_p, ctypes.c_uint, c_void_p, ctypes.c_uint]
        hwnd = None
        for _ in range(60):
            hwnd = u32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return

        def setv(attr, val):
            v = c_int(val)
            return dwm.DwmSetWindowAttribute(hwnd, attr, byref(v), 4)
        if setv(20, 1 if dark else 0) != 0:
            setv(19, 1 if dark else 0)
        setv(35, cref(bg))
        setv(36, cref(fg))
        setv(34, cref(bd))
    except Exception as e:
        print("titlebar:", e)


def fs_fix(title):
    if not IS_WIN:
        return
    try:
        import ctypes
        from ctypes import c_void_p, c_int, c_uint, c_ssize_t, byref
        u32 = ctypes.windll.user32
        u32.FindWindowW.restype = c_void_p
        u32.FindWindowW.argtypes = [c_void_p, ctypes.c_wchar_p]
        hw = u32.FindWindowW(None, title)
        if not hw:
            return
        u32.SetWindowPos.argtypes = [c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_uint]
        u32.SetWindowPos(hw, c_void_p(-2), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
        getl = getattr(u32, "GetWindowLongPtrW", None) or u32.GetWindowLongW
        setl = getattr(u32, "SetWindowLongPtrW", None) or u32.SetWindowLongW
        getl.restype, getl.argtypes = c_ssize_t, [c_void_p, c_int]
        setl.restype, setl.argtypes = c_ssize_t, [c_void_p, c_int, c_ssize_t]
        st = getl(hw, -16)
        if st & 0x00C00000:
            setl(hw, -16, st & ~0x00C40000)

            class RECT(ctypes.Structure):
                _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

            class MI(ctypes.Structure):
                _fields_ = [("cb", ctypes.c_ulong), ("mon", RECT), ("work", RECT), ("flags", ctypes.c_ulong)]
            u32.MonitorFromWindow.restype = c_void_p
            u32.MonitorFromWindow.argtypes = [c_void_p, ctypes.c_ulong]
            u32.GetMonitorInfoW.argtypes = [c_void_p, c_void_p]
            mi = MI()
            mi.cb = ctypes.sizeof(MI)
            if u32.GetMonitorInfoW(u32.MonitorFromWindow(hw, 2), byref(mi)):
                m = mi.mon
                u32.SetWindowPos(hw, None, m.l, m.t, m.r - m.l, m.b - m.t, 0x0020 | 0x0004 | 0x0010)
    except Exception as e:
        print("fs_fix:", e)


FSAVE = {}


def win_fullscreen(title, on):
    import ctypes
    from ctypes import c_void_p, c_int, c_uint, c_ssize_t, byref, sizeof

    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class WP(ctypes.Structure):
        _fields_ = [("length", c_uint), ("flags", c_uint), ("showCmd", c_uint), ("pmin", POINT), ("pmax", POINT), ("rc", RECT)]

    class MI(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("mon", RECT), ("work", RECT), ("flags", ctypes.c_ulong)]
    u = ctypes.windll.user32
    u.FindWindowW.restype = c_void_p
    u.FindWindowW.argtypes = [c_void_p, ctypes.c_wchar_p]
    hw = u.FindWindowW(None, title)
    if not hw:
        return False
    getl = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
    setl = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
    getl.restype, getl.argtypes = c_ssize_t, [c_void_p, c_int]
    setl.restype, setl.argtypes = c_ssize_t, [c_void_p, c_int, c_ssize_t]
    u.SetWindowPos.argtypes = [c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_uint]
    u.GetWindowPlacement.argtypes = [c_void_p, c_void_p]
    u.SetWindowPlacement.argtypes = [c_void_p, c_void_p]
    u.GetWindowRect.argtypes = [c_void_p, c_void_p]
    u.ShowWindow.argtypes = [c_void_p, c_int]
    u.IsZoomed.argtypes = [c_void_p]
    u.MonitorFromWindow.restype = c_void_p
    u.MonitorFromWindow.argtypes = [c_void_p, ctypes.c_ulong]
    u.GetMonitorInfoW.argtypes = [c_void_p, c_void_p]
    NZ, NA, NO, FC = 0x0004, 0x0010, 0x0200, 0x0020

    def settle(x, y, w, h):
        u.SetWindowPos(hw, None, x, y, max(1, w - 1), h, NZ | NA | NO)
        time.sleep(0.04)
        u.SetWindowPos(hw, None, x, y, w, h, NZ | NA | NO | FC)
    if on:
        if "style" not in FSAVE:
            wp, rc = WP(), RECT()
            wp.length = sizeof(WP)
            u.GetWindowPlacement(hw, byref(wp))
            u.GetWindowRect(hw, byref(rc))
            FSAVE.update(style=getl(hw, -16), wp=wp, rect=(rc.l, rc.t, rc.r - rc.l, rc.b - rc.t),
                         zoomed=bool(u.IsZoomed(hw)))
        if u.IsZoomed(hw):
            u.ShowWindow(hw, 9)
        mi = MI()
        mi.cb = sizeof(MI)
        u.GetMonitorInfoW(u.MonitorFromWindow(hw, 2), byref(mi))
        setl(hw, -16, getl(hw, -16) & ~(0x00C00000 | 0x00040000))
        m = mi.mon
        w, h = m.r - m.l, m.b - m.t
        u.SetWindowPos(hw, c_void_p(-2), m.l, m.t, w, h, FC | NO | 0x0040)
        settle(m.l, m.t, w, h)
        return True
    if "style" in FSAVE:
        style, wp, rect, zoomed = FSAVE.pop("style"), FSAVE.pop("wp"), FSAVE.pop("rect"), FSAVE.pop("zoomed")
        setl(hw, -16, style)
        if zoomed:
            u.SetWindowPlacement(hw, byref(wp))
            u.SetWindowPos(hw, None, 0, 0, 0, 0, 0x0002 | 0x0001 | NZ | NO | FC)
        else:
            x, y, w, h = rect
            u.SetWindowPos(hw, None, x, y, w, h, NZ | NA | NO | FC)
            settle(x, y, w, h)
    return True


def watch_restore(title):
    if not IS_WIN:
        return
    import ctypes
    from ctypes import c_void_p, c_int, c_ulong
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.FindWindowW.restype = c_void_p
    u.FindWindowW.argtypes = [c_void_p, ctypes.c_wchar_p]
    u.IsIconic.argtypes = [c_void_p]
    u.GetForegroundWindow.restype = c_void_p
    u.GetWindowThreadProcessId.argtypes = [c_void_p, c_void_p]
    u.GetWindowThreadProcessId.restype = c_ulong
    u.AttachThreadInput.argtypes = [c_ulong, c_ulong, c_int]
    u.SetForegroundWindow.argtypes = [c_void_p]
    u.BringWindowToTop.argtypes = [c_void_p]
    u.FlashWindow.argtypes = [c_void_p, c_int]
    k.GetCurrentThreadId.restype = c_ulong
    was = False
    while True:
        time.sleep(0.25)
        try:
            hw = u.FindWindowW(None, title)
            if not hw:
                continue
            ic = bool(u.IsIconic(hw))
            if was and not ic:
                time.sleep(0.15)
                fg = u.GetForegroundWindow()
                if fg != hw:
                    me = k.GetCurrentThreadId()
                    ft = u.GetWindowThreadProcessId(fg, None) if fg else 0
                    if ft and ft != me:
                        u.AttachThreadInput(me, ft, 1)
                    u.BringWindowToTop(hw)
                    u.SetForegroundWindow(hw)
                    if ft and ft != me:
                        u.AttachThreadInput(me, ft, 0)
                u.FlashWindow(hw, 0)
            was = ic
        except Exception:
            pass


class Api:
    def __init__(self):
        self._win = None
        self._max = True
        self._full = False
        self._pw = False

    def caption(self, bg, fg, bd, dark):
        if all(isinstance(x, str) and HEX.match(x) for x in (bg, fg, bd)):
            style_titlebar(TITLE, bg, fg, bd, bool(dark))

    def minimize(self):
        self._win.minimize()

    def toggle_max(self):
        if self._max:
            self._win.restore()
        else:
            self._win.maximize()
        self._max = not self._max

    def _apply(self, want):
        want = bool(want)
        if want == self._full:
            return self._full
        ok = False
        if IS_WIN and not self._pw:
            try:
                ok = win_fullscreen(TITLE, want)
            except Exception as e:
                print("fullscreen:", e)
        if not ok:
            try:
                self._win.toggle_fullscreen()
                self._pw = want
                if want:
                    threading.Timer(0.35, lambda: fs_fix(TITLE)).start()
            except Exception as e:
                print("fullscreen fallback:", e)
                return self._full
        self._full = want
        s = load()
        s["fullscreen"] = want
        save(s)
        return want

    def fullscreen(self):
        return self._apply(not self._full)

    def set_fullscreen(self, want):
        return self._apply(want)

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
        fs = bool(load()["fullscreen"])
        kw = dict(width=1100, height=760, min_size=(400, 480), background_color="#0b1020", js_api=api,
                  maximized=True, text_select=True)
        late = None
        try:
            win = wv.create_window(TITLE, url, **kw)
        except TypeError:
            kw.pop("maximized", None)
            win = wv.create_window(TITLE, url, **kw)
            late = lambda: win.maximize()
        api._win = win

        def ready():
            t = load()["theme"]
            dk = _lum(t["panel"]) < 0.42
            style_titlebar(TITLE, t["c1"], "#eef2fb" if dk else "#12161f", t["panel"], dk)
            threading.Thread(target=watch_restore, args=(TITLE,), daemon=True).start()
            if late:
                late()
            if fs:
                time.sleep(0.7)
                api.set_fullscreen(True)
        wv.start(ready)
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
