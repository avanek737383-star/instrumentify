#!/usr/bin/env python3
import os
import sys
import time
import atexit
import signal
import socket
import qrcode
import threading
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CERT_FILE = Path.home() / ".mkcert" / "localhost.pem"
KEY_FILE = Path.home() / ".mkcert" / "localhost-key.pem"


def has_mkcert():
    return CERT_FILE.exists() and KEY_FILE.exists()


def open_in_safari(url):
    # Open as a TAB in Safari's current window, not a new window.
    # If Safari has no window open, a new window is created for the page.
    safari_app = "/Applications/Safari.app"
    if os.path.exists(safari_app):
        script = (
            "on run argv\n"
            "  set targetURL to item 1 of argv\n"
            "  tell application \"Safari\"\n"
            "    if (count of windows) > 0 then\n"
            "      tell front window\n"
            "        set current tab to (make new tab with properties {URL:targetURL})\n"
            "      end tell\n"
            "    else\n"
            "      make new document with properties {URL:targetURL}\n"
            "    end if\n"
            "    activate\n"
            "  end tell\n"
            "end run\n"
            )
        try:
            result = subprocess.run(
                ["/usr/bin/osascript", "-e", script, url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )
            if result.returncode == 0:
                return
        except Exception:
            pass
    subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_reo_watcher(url, opener):
    """Keystroke watcher for the "reo" shortcut.

    Typing r-e-o (any case, NO Enter) in this terminal re-opens the
    service page in Safari. A daemon thread reads stdin one character
    at a time and keeps a rolling 3-character buffer; the moment it
    spells "reo" the opener runs again. The server (main thread) is
    not touched. On a real terminal the tty is put into cbreak mode
    with ECHO restored (so typed keys still show) and ISIG left on
    (so Ctrl+C keeps working through the normal signal handlers);
    the original tty state is restored at exit. Ctrl+D arrives as a
    plain byte in cbreak mode and simply clears any partial match.
    """
    def _watch():
        fd = 0
        try:
            if sys.stdin.isatty():
                import termios
                import tty

                saved = termios.tcgetattr(fd)
                tty.setcbreak(fd)
                mode = termios.tcgetattr(fd)
                mode[3] |= termios.ECHO  # setcbreak clears ECHO; turn it back on
                termios.tcsetattr(fd, termios.TCSADRAIN, mode)
                atexit.register(
                    lambda: termios.tcsetattr(fd, termios.TCSADRAIN, saved)
                )
        except Exception:
            pass
        buf = ""
        try:
            while True:
                data = os.read(fd, 1)
                if not data:
                    break  # EOF — nothing left to watch
                ch = data.decode("utf-8", errors="ignore")
                if not ch:
                    continue
                if ch in ("\x03", "\x04"):
                    buf = ""
                    continue
                buf = (buf + ch)[-3:]
                if buf.lower() == "reo":
                    buf = ""
                    print("\n[reo] Re-opening the page in Safari…", flush=True)
                    try:
                        opener(url)
                    except Exception:
                        pass
        except OSError:
            pass

    threading.Thread(target=_watch, daemon=True).start()

def open_safari_when_ready(host, port, url, timeout=60.0):
    def _wait():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    open_in_safari(url)
                    return
            except OSError:
                time.sleep(0.25)
    threading.Thread(target=_wait, daemon=True).start()

def get_tailscale_info():
    ip = "127.0.0.1"
    hostname = socket.gethostname()
    try:
        res = subprocess.run(["tailscale", "ip", "-4"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and res.stdout.strip():
            lines = res.stdout.strip().splitlines()
            for line in lines:
                candidate = line.strip()
                if candidate.count('.') == 3:
                    ip = candidate
                    break
    except Exception:
        pass
        
    try:
        res = subprocess.run(["tailscale", "status", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            import json
            data = json.loads(res.stdout)
            dns = data.get("Self", {}).get("DNSName", "").rstrip(".")
            if dns:
                hostname = dns
    except Exception:
        pass

    return ip, hostname

def start_tailscale_serve(port=8585, use_tls=False):
    target = f"https+insecure://127.0.0.1:{port}" if use_tls else str(port)
    try:
        subprocess.run(
            ["tailscale", "serve", "--bg", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False
        )
    except Exception:
        pass

def stop_tailscale_serve():
    try:
        subprocess.run(
            ["tailscale", "serve", "--https=443", "off"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5
        )
    except Exception:
        pass

def print_banner(local_url, tailscale_https_url, direct_ip_url, qr_data):
    cyan = "\033[96m"
    green = "\033[92m"
    yellow = "\033[93m"
    bold = "\033[1m"
    dim = "\033[2m"
    reset = "\033[0m"

    print(f"\n{cyan}{bold}======================================================================{reset}")
    print(f"      {bold}🎸 LOCAL INSTRUMENT-IFY STUDIO (TAILNET HTTPS ACTIVE){reset}")
    print(f"{cyan}{bold}======================================================================{reset}")
    print(f" • {bold}AI Model:{reset}               HTDemucs (Hybrid Transformer Neural Network)")
    print(f" • {bold}Hardware Acceleration:{reset}  Apple Silicon Metal (MPS)")
    print(f" • {bold}Network Exposure:{reset}       Tailscale Tailnet (Private & Secure HTTPS)")
    print(f"{cyan}----------------------------------------------------------------------{reset}")
    print(f" • {bold}Local URL:{reset}              {green}{local_url}{reset}")
    print(f" • {bold}Tailscale HTTPS URL:{reset}    {green}{tailscale_https_url}{reset}")
    if direct_ip_url != tailscale_https_url:
        print(f" • {bold}Direct Tailscale IP:{reset}    {dim}{direct_ip_url}{reset}")
    print(f"{cyan}----------------------------------------------------------------------{reset}")
    print(f" {yellow}Scan from your Phone / iPad on your Tailnet to open instantly:{reset}\n")

    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(qr_data)
        qr.print_ascii(invert=True)
    except Exception:
        pass

    print(f"\n{dim}To stop: Press Ctrl+C in this window or close this tab.{reset}")
    print(f"{cyan}{bold}======================================================================{reset}\n")

def main():
    os.chdir(str(BASE_DIR))
    ts_ip, ts_host = get_tailscale_info()
    use_tls = has_mkcert()
    scheme = "https" if use_tls else "http"

    port = int(os.environ.get("PORT", 8585))
    local_url = f"{scheme}://localhost:{port}"

    if "." in ts_host:
        tailscale_https_url = f"https://{ts_host}/"
    else:
        tailscale_https_url = f"{scheme}://{ts_ip}:{port}"
    direct_ip_url = f"{scheme}://{ts_ip}:{port}"

    # Pre-check if port is already bound
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(('127.0.0.1', port)) == 0:
            print(f"\n\033[93m⚠️  Port {port} is already in use by an active Instrument-ify instance!\033[0m")
            print(f" • Local URL:           {local_url}")
            print(f" • Tailscale HTTPS URL: {tailscale_https_url}")
            print(f" • Direct Tailscale IP: {direct_ip_url}")
            print(f"\n\033[2mTo restart: lsof -ti:{port} | xargs kill -9\033[0m\n")
            open_in_safari(local_url)
            return

    # Start Tailscale HTTPS serve proxy
    start_tailscale_serve(port, use_tls=use_tls)

    # Register cleanup handlers to turn off Tailscale serve on exit
    cleaned = False
    def cleanup(*args):
        nonlocal cleaned
        if not cleaned:
            cleaned = True
            stop_tailscale_serve()

    atexit.register(cleanup)
    # No custom SIGINT/SIGTERM handlers: uvicorn installs its own and owns
    # teardown (first Ctrl+C = graceful shutdown, second = force exit).
    # The serve cleanup runs exactly once via the finally block below,
    # with atexit as a backstop; the `cleaned` flag keeps it single-shot.

    # Banner with QR code targeting Tailscale HTTPS URL
    print_banner(local_url, tailscale_https_url, direct_ip_url, tailscale_https_url)

    # Auto-open local Mac URL in Safari once server is listening
    open_safari_when_ready("127.0.0.1", port, local_url)

    print("💡 Just type reo here anytime to re-open the page tab — no Enter needed.")
    start_reo_watcher(local_url, open_in_safari)

    # Launch server
    try:
        import uvicorn
        from server import app
        uvicorn_kwargs = dict(host="0.0.0.0", port=port, log_level="warning",
                              timeout_graceful_shutdown=3)
        if use_tls:
            uvicorn_kwargs["ssl_certfile"] = str(CERT_FILE)
            uvicorn_kwargs["ssl_keyfile"] = str(KEY_FILE)
        uvicorn.run(app, **uvicorn_kwargs)
    finally:
        cleanup()

if __name__ == "__main__":
    main()
