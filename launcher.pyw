"""KaraStrum launcher (installed version): a small control window + the default browser.

    pythonw.exe launcher.pyw [--no-browser] [--hidden]     start (or, if already running, just open the browser)
    python.exe  launcher.pyw --stop                         stop a running KaraStrum (used by the uninstaller)

Starts server.py with the Python environment of the first-run setup (%LOCALAPPDATA%\\KaraStrum\\env,
created here from the bundled Python when missing) in installed mode, on the first free port from
8765, bound to 127.0.0.1 only. The window shows the state and has: open KaraStrum, open the song
library folder, setup / components, update the YouTube downloader (yt-dlp), log folder, quit. When the
server's update check (karastrum/update.py: at most once a day, can be turned off in setup.html) knows a
newer release, the window shows it with buttons that open the release page / the installer download in the
browser - nothing is downloaded or installed by the launcher itself.
Closing the window quits KaraStrum. The server's output (and every analysis error) goes to
logs\\server.log, which the window's "開啟記錄檔" button opens; pythonw.exe has no console, so the
launcher's own output, warnings and tracebacks go to logs\\launcher.log instead of nowhere.
Standard library + tkinter only (runs on the bundled interpreter, before anything is installed).
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
os.environ["KARASTRUM_MODE"] = "installed"

from karastrum import __version__, paths  # noqa: E402


def _capture_output():
    """pythonw.exe has no console (sys.stdout / sys.stderr are None): every print, warning and traceback -
    of this process, its threads and tkinter callbacks - would vanish. Append them to logs\\launcher.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        f = open(paths.logs_dir() / "launcher.log", "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return
    f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} launcher {__version__} {' '.join(sys.argv[1:])} =====\n")
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


_capture_output()
from karastrum import setup_api as SETUP  # noqa: E402

SETUP.configure_environment()
RUN_FILE = paths.local_dir() / "run" / "launcher.json"
PORTS = list(range(8765, 8800))
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def log_error(msg: str):
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        with open(paths.logs_dir() / "launcher.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg.rstrip()}\n")
    except OSError:
        pass


# ------------------------------------------------------------------ small helpers

def call(port: int, method: str, path: str, body: dict | None = None, token: str | None = None,
         timeout: float = 5) -> tuple[int, dict | None, str]:
    """(status, json or None, Server header) of a request to the local server; (0, None, '') if unreachable."""
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-KaraStrum-Control"] = token
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        raw = r.read()
        try:
            j = json.loads(raw.decode("utf-8"))
        except ValueError:
            j = None
        return r.status, j, r.getheader("Server") or ""
    except OSError:
        return 0, None, ""


def alive(port: int) -> bool:
    st, _, server = call(port, "GET", "/api/library", timeout=3)
    return st == 200 and server.startswith(("KaraStrum", "AutoStrum"))  # AutoStrum: legacy (pre-rename) server


def free_port() -> int:
    for p in PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def process_image(pid: int) -> str | None:
    """Full path of a running process' executable (None when it does not run)."""
    if os.name != "nt" or not pid:
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
            return None
        buf = ctypes.create_unicode_buffer(32768)
        n = wintypes.DWORD(len(buf))
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
        return ""
    finally:
        k32.CloseHandle(h)


def ours(pid: int) -> bool:
    """True if pid runs one of our interpreters (bundled Python or the env) - guards against PID reuse."""
    img = process_image(pid)
    if not img:
        return False
    img = os.path.normcase(os.path.abspath(img))
    roots = [SETUP.base_python().parent, paths.env_dir()]
    return any(img.startswith(os.path.normcase(str(r)) + os.sep) for r in roots)


def read_run() -> dict:
    try:
        v = json.loads(RUN_FILE.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def write_run(d: dict):
    RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUN_FILE.with_name(RUN_FILE.name + ".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, RUN_FILE)


def clear_run(launcher_pid: int):
    if read_run().get("launcher_pid") == launcher_pid:
        try:
            RUN_FILE.unlink()
        except OSError:
            pass


def single_instance() -> bool:
    """Named mutex per data folder: False when another launcher already owns it."""
    if os.name != "nt":
        return True
    import ctypes

    # one instance also across an update from the pre-rename version: the mutex keeps its legacy name
    name = "Local\\AutoStrum-" + hashlib.sha1(str(paths.local_dir()).lower().encode("utf-8")).hexdigest()[:16]  # legacy
    single_instance.handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def open_url(url: str):
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        log_error("webbrowser: " + traceback.format_exc())


def release_link(url) -> str | None:
    """A link of the update check, only when it points into the project's own GitHub releases."""
    from karastrum import update
    ok = isinstance(url, str) and len(url) < 400 and url.startswith(f"https://github.com/{update.REPO}/releases/")
    return url if ok else None


def open_path(p: Path):
    p.mkdir(parents=True, exist_ok=True)
    os.startfile(str(p))  # noqa: S606 - our own folders


def open_log():
    """server.log in the default text viewer (the logs folder when there is none yet)."""
    f = paths.logs_dir() / "server.log"
    if f.is_file():
        os.startfile(str(f))  # noqa: S606 - our own log file
    else:
        open_path(paths.logs_dir())


def last_error(max_bytes: int = 64 << 10) -> str:
    """The last error line of server.log (e.g. the final line of a traceback), for the window."""
    try:
        with open(paths.logs_dir() / "server.log", "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - max_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for ln in reversed(lines):
        s = ln.strip()
        if s and ("Error" in s or "Exception" in s or "錯誤" in s) and not s.startswith("File "):
            return s[:200]
    return ""


# ------------------------------------------------------------------ the server process

class ServerProc:
    def __init__(self, on_log=lambda s: None):
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.token = ""
        self.on_log = on_log
        self.expect_exit = False
        self.closing = False  # the window is closing: a server that finishes starting now is stopped again

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        if not SETUP.env_python().is_file():
            self.on_log("第一次啟動：正在準備 Python 環境（約 10–30 秒）…")
        py = SETUP.ensure_env(self.on_log)
        self.port = free_port()
        self.token = secrets.token_urlsafe(24)
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        logf = paths.logs_dir() / "server.log"
        try:
            if logf.is_file() and logf.stat().st_size > (2 << 20):
                os.replace(logf, logf.with_name("server.prev.log"))
        except OSError:
            pass
        out = open(logf, "a", encoding="utf-8")
        out.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} KaraStrum {__version__}, port {self.port} =====\n")
        out.flush()
        env = dict(os.environ, KARASTRUM_CONTROL_TOKEN=self.token, PYTHONUNBUFFERED="1",
                   PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"):
            env.pop(k, None)
        self.expect_exit = False
        self.proc = subprocess.Popen([str(py), "-X", "utf8", str(APP / "server.py"), "--port", str(self.port), "--quiet"],
                                     cwd=str(APP), env=env, stdout=out, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        out.close()
        t0 = time.time()
        while time.time() - t0 < 90:
            if self.proc.poll() is not None:
                why = last_error()
                raise RuntimeError("伺服器啟動失敗" + (f"：{why}" if why else "") + "（按「開啟記錄檔」看完整內容）")
            if alive(self.port):
                if self.closing:
                    self.stop()
                    return
                write_run({"launcher_pid": os.getpid(), "server_pid": self.proc.pid, "port": self.port,
                           "token": self.token, "started": time.time(), "version": __version__})
                return
            time.sleep(0.3)
        raise RuntimeError("伺服器 90 秒內沒有回應（按「開啟記錄檔」看完整內容）")

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self, timeout: float = 15) -> None:
        if not self.running():
            return
        self.expect_exit = True
        call(self.port, "POST", "/api/quit", {}, token=self.token, timeout=5)
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            SETUP.kill_tree(self.proc.pid)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                pass


def stop_running(timeout: float = 20) -> int:
    """--stop: ask a running KaraStrum (run file) to quit; end its processes by PID if it does not."""
    run = read_run()
    if not run:
        return 0
    port, token = int(run.get("port") or 0), run.get("token")
    spid, lpid = int(run.get("server_pid") or 0), int(run.get("launcher_pid") or 0)
    if port and token:
        call(port, "POST", "/api/quit", {}, token=token, timeout=5)
    t0 = time.time()
    while time.time() - t0 < timeout and ((spid and ours(spid)) or (lpid and ours(lpid))):
        time.sleep(0.3)
    for pid in (spid, lpid):
        if pid and ours(pid):
            SETUP.kill_tree(pid)
    try:
        RUN_FILE.unlink()
    except OSError:
        pass
    return 0


# ------------------------------------------------------------------ the window

def run_gui(args) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    srv = ServerProc()
    try:  # crisp text on scaled (125 % / 150 %) displays
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    root = tk.Tk()
    root.report_callback_exception = lambda *exc: log_error("tkinter: " + "".join(traceback.format_exception(*exc)))
    root.title("KaraStrum")
    root.resizable(False, False)
    try:
        root.iconbitmap(str(APP / "packaging" / "karastrum.ico"))
    except tk.TclError:
        pass
    font = ("Microsoft JhengHei UI", 10)
    style = ttk.Style(root)
    style.configure(".", font=font)
    style.configure("Title.TLabel", font=("Microsoft JhengHei UI", 15, "bold"))
    style.configure("Big.TButton", font=("Microsoft JhengHei UI", 11, "bold"), padding=(10, 8))
    style.configure("Dim.TLabel", foreground="#666666", font=("Microsoft JhengHei UI", 9))

    frm = ttk.Frame(root, padding=16)
    frm.grid(sticky="nsew")
    ttk.Label(frm, text="KaraStrum", style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frm, text=f"版本 {__version__}", style="Dim.TLabel").grid(row=0, column=1, sticky="e")
    state = tk.StringVar(value="● 啟動中…")
    state_lbl = tk.Label(frm, textvariable=state, font=font, fg="#9a6700", anchor="w")
    state_lbl.grid(row=1, column=0, columnspan=2, sticky="we", pady=(4, 10))

    b_open = ttk.Button(frm, text="開啟 KaraStrum", style="Big.TButton", command=lambda: open_url(srv.url))
    b_open.grid(row=2, column=0, columnspan=2, sticky="we")
    b_lib = ttk.Button(frm, text="開啟曲庫資料夾", command=lambda: open_path(paths.library_dir()))
    b_lib.grid(row=3, column=0, sticky="we", pady=(8, 0), padx=(0, 4))
    b_setup = ttk.Button(frm, text="設定與元件", command=lambda: open_url(srv.url + "setup.html"))
    b_setup.grid(row=3, column=1, sticky="we", pady=(8, 0), padx=(4, 0))
    b_ytdlp = ttk.Button(frm, text="更新 YouTube 下載元件")
    b_ytdlp.grid(row=4, column=0, sticky="we", pady=(6, 0), padx=(0, 4))
    b_libdir = ttk.Button(frm, text="變更曲庫位置…")
    b_libdir.grid(row=4, column=1, sticky="we", pady=(6, 0), padx=(4, 0))
    b_logs = ttk.Button(frm, text="開啟記錄檔", command=open_log)
    b_logs.grid(row=5, column=0, sticky="we", pady=(6, 0), padx=(0, 4))
    b_about = ttk.Button(frm, text="關於與授權", command=lambda: open_url(srv.url + "about.html"))
    b_about.grid(row=5, column=1, sticky="we", pady=(6, 0), padx=(4, 0))
    msg = tk.StringVar(value="")
    ttk.Label(frm, textvariable=msg, style="Dim.TLabel", wraplength=330, justify="left").grid(
        row=6, column=0, columnspan=2, sticky="we", pady=(10, 0))
    b_quit = ttk.Button(frm, text="結束 KaraStrum")
    b_quit.grid(row=7, column=0, columnspan=2, sticky="we", pady=(10, 0))
    ttk.Label(frm, text="使用期間請保持這個視窗開著（可以縮小）；關閉就會結束 KaraStrum。",
              style="Dim.TLabel", wraplength=330).grid(row=8, column=0, columnspan=2, sticky="w", pady=(6, 0))
    upd_frame = ttk.Frame(frm)  # shown (row 9) only when a newer KaraStrum release is known
    upd_var = tk.StringVar(value="")
    tk.Label(upd_frame, textvariable=upd_var, font=font, fg="#1565c0", anchor="w", justify="left",
             wraplength=330).grid(row=0, column=0, columnspan=2, sticky="we")
    b_upd = ttk.Button(upd_frame, text="開啟下載頁")
    b_upd.grid(row=1, column=0, sticky="we", pady=(4, 0), padx=(0, 4))
    b_inst = ttk.Button(upd_frame, text="下載安裝檔")
    upd_frame.columnconfigure(0, weight=1, uniform="u")
    upd_frame.columnconfigure(1, weight=1, uniform="u")
    frm.columnconfigure(0, weight=1, uniform="c")
    frm.columnconfigure(1, weight=1, uniform="c")
    server_buttons = (b_open, b_setup, b_ytdlp, b_libdir, b_about)
    busy = {"v": False}

    def ui(fn, *a, **kw):  # run on the tk thread (b_quit.configure(text=...) needs the keyword)
        root.after(0, lambda: fn(*a, **kw))

    def set_state(text: str, color: str):
        state.set(text)
        state_lbl.configure(fg=color)

    def enable(on: bool):
        for b in server_buttons:
            b.state(["!disabled"] if on else ["disabled"])

    def show_update(j: dict):
        url = release_link(j.get("url"))
        if not url:
            return
        upd_var.set(f"有新版本 KaraStrum {j.get('latest')}（目前 {__version__}）：下載安裝檔執行即可更新，"
                    "曲庫、元件與模型都會保留。")
        b_upd.configure(command=lambda: open_url(url))
        inst = release_link((j.get("installer") or {}).get("url"))
        if inst:
            b_inst.configure(command=lambda: open_url(inst))
            b_inst.grid(row=1, column=1, sticky="we", pady=(4, 0), padx=(4, 0))
        upd_frame.grid(row=9, column=0, columnspan=2, sticky="we", pady=(10, 0))

    def poll_update(port: int):
        # the server checks in the background a moment after it starts (at most once a day); just read it
        for wait in (1, 10, 25):
            time.sleep(wait)
            if not srv.running() or srv.port != port:
                return
            st, j, _ = call(port, "GET", "/api/update", timeout=5)
            if st == 200 and j and j.get("newer"):
                ui(show_update, j)
                return

    def start(first: bool):
        enable(False)
        set_state("● 啟動中…", "#9a6700")

        def work():
            try:
                srv.on_log = lambda s: ui(msg.set, s)
                srv.start()
            except Exception as e:  # noqa: BLE001
                log_error("start: " + traceback.format_exc())
                ui(set_state, "● 無法啟動", "#c62828")
                ui(msg.set, f"{e}")
                ui(b_quit.configure, text="重新啟動")
                return
            ui(set_state, f"● 執行中　{srv.url}", "#1b7f3b")
            ui(msg.set, "")
            ui(enable, True)
            ui(b_quit.configure, text="結束 KaraStrum")
            threading.Thread(target=poll_update, args=(srv.port,), daemon=True).start()
            if first and not args.no_browser:
                st, j, _ = call(srv.port, "GET", "/api/setup/status", timeout=20)
                open_url(srv.url + ("" if (st == 200 and j and j.get("ready")) else "setup.html"))

        threading.Thread(target=work, daemon=True).start()

    def quit_all():
        if srv.running():
            st, j, _ = call(srv.port, "GET", "/api/setup/status", timeout=10)
            if st == 200 and j and (j.get("busy") or j.get("job")):
                if not messagebox.askyesno("KaraStrum", "還有下載、分析或安裝正在進行，結束會中斷它們。確定要結束嗎？",
                                           parent=root):
                    return
        srv.closing = True
        set_state("● 正在結束…", "#9a6700")
        enable(False)
        b_quit.state(["disabled"])

        def work():
            srv.stop()
            clear_run(os.getpid())
            ui(root.destroy)

        threading.Thread(target=work, daemon=True).start()

    def on_quit_button():
        if srv.running() or b_quit.cget("text") != "重新啟動":
            quit_all()
        else:
            start(False)

    def restart(note: str):
        def work():
            srv.stop()
            ui(start, False)
            ui(msg.set, note)

        enable(False)
        threading.Thread(target=work, daemon=True).start()

    def update_ytdlp():
        if busy["v"]:
            return
        busy["v"] = True
        b_ytdlp.state(["disabled"])
        msg.set("正在更新 YouTube 下載元件（yt-dlp）…")

        def work():
            try:
                st, j, _ = call(srv.port, "POST", "/api/setup/update-ytdlp", {}, timeout=10)
                if st != 200 or not j or "job" not in j:
                    ui(msg.set, (j or {}).get("error") or "無法開始更新")
                    return
                jid = j["job"]
                while True:
                    time.sleep(1)
                    st, v, _ = call(srv.port, "GET", f"/api/jobs/{jid}", timeout=10)
                    if st != 200 or not v:
                        ui(msg.set, "和伺服器的連線中斷")
                        return
                    if v["status"] in ("done", "error", "cancelled"):
                        break
                if v["status"] != "done":
                    ui(msg.set, "更新失敗：" + (v.get("error") or ""))
                    return
                r = v.get("result") or {}
                if not r.get("changed"):
                    ui(msg.set, f"已經是最新版（yt-dlp {r.get('after')}）")
                    return
                st, s, _ = call(srv.port, "GET", "/api/setup/status", timeout=10)
                if st == 200 and s and not s.get("busy"):
                    ui(restart, f"已更新 yt-dlp {r.get('before')} → {r.get('after')}，並重新啟動 KaraStrum")
                else:
                    ui(msg.set, f"已更新 yt-dlp → {r.get('after')}；目前有工作在進行，下次啟動 KaraStrum 時生效")
            finally:
                busy["v"] = False
                ui(lambda: b_ytdlp.state(["!disabled"]))

        threading.Thread(target=work, daemon=True).start()

    def change_library():
        if paths.getenv(paths.ENV_LIBRARY) or paths.getenv(paths.ENV_DATA):
            messagebox.showinfo("KaraStrum", "曲庫位置目前由環境變數 KARASTRUM_LIBRARY／KARASTRUM_DATA 指定，"
                                "請改那個設定。", parent=root)
            return
        d = filedialog.askdirectory(parent=root, title="選擇曲庫資料夾", initialdir=str(paths.library_dir()),
                                    mustexist=False)
        if not d:
            return
        p = Path(d)
        try:
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".karastrum-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            messagebox.showerror("KaraStrum", "無法寫入這個資料夾，請選別的位置。", parent=root)
            return
        SETUP.save_settings(library=str(p))
        restart(f"曲庫改為：{p}（原本的歌曲不會自動搬移）")

    b_ytdlp.configure(command=update_ytdlp)
    b_libdir.configure(command=change_library)
    b_quit.configure(command=on_quit_button)
    root.protocol("WM_DELETE_WINDOW", quit_all)

    def watch():
        p = srv.proc
        if p is not None and p.poll() is not None and not srv.expect_exit:
            code = p.returncode
            srv.proc = None
            if code == 0:  # /api/quit from outside (uninstaller, --stop): go away too
                clear_run(os.getpid())
                root.destroy()
                return
            log_error(f"server exited with {code}")
            set_state("● 伺服器意外停止", "#c62828")
            why = last_error()
            msg.set((f"最後的錯誤：{why}\n" if why else "") + "按「開啟記錄檔」看完整內容；按下方按鈕重新啟動。")
            enable(False)
            b_quit.configure(text="重新啟動")
        root.after(1000, watch)

    if args.hidden:
        root.withdraw()
    root.after(1000, watch)
    start(True)
    root.mainloop()
    if srv.running():  # window closed some other way
        srv.stop()
    clear_run(os.getpid())
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="KaraStrum launcher")
    ap.add_argument("--stop", action="store_true", help="stop a running KaraStrum and exit")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--hidden", action="store_true", help="no window (tests)")
    args = ap.parse_args(argv)
    if args.stop:
        return stop_running()
    if not single_instance():  # already running: just bring up the browser
        t0 = time.time()
        while time.time() - t0 < 60:
            run = read_run()
            if run.get("port") and alive(int(run["port"])):
                if not args.no_browser:
                    open_url(f"http://127.0.0.1:{int(run['port'])}/")
                return 0
            time.sleep(0.5)
        return 0
    try:
        return run_gui(args)
    except Exception:  # noqa: BLE001 - pythonw has no console: keep the reason
        log_error("launcher: " + traceback.format_exc())
        raise


if __name__ == "__main__":
    sys.exit(main())
