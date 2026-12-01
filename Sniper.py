from datetime import datetime
import itertools
from pathlib import Path
import random
import string
import threading
import time
import requests

MOJANG_URL = "https://api.mojang.com/users/profiles/minecraft/{name}"

PROXIES = []

ALPHANUMERIC_CHARSET = string.ascii_lowercase + string.digits
NUMERIC_CHARSET = string.digits
COOLDOWN_SECONDS = 1
REQUEST_DELAY_SECONDS = 0.6
RATE_LIMIT_PAUSE_SECONDS = 15
BATCH_SIZE = 10
PAUSE_DURATIONS = {
    "1": 5,
    "2": 10,
    "3": 15,
    "4": 20,
    "5": 25,
    "6": 30,
}

# Auto-creates a folder right next to the script on any machine.
# To use the current user's Desktop instead, change to:
# OUTPUT_DIR = Path.home() / "Desktop" / "Available Usernames"
OUTPUT_DIR = Path(__file__).resolve().parent / "available_usernames"
ERROR_LOG_FILE = OUTPUT_DIR / "errors.log"
FILE_LOCK = threading.Lock()
PAUSE_EVENT = threading.Event()
STOP_EVENT = threading.Event()

WHITE_BOLD = "\033[1;97m"
RESET = "\033[0m"

BANNER = rf"""{WHITE_BOLD}
 . . . . . .   . . . . . .   . . . . . .   . . . . . .   . . . . . .   . . . . . .
 .             . .     . .       . .       . .     . .   .         .   . .     . .
 . . . . . .   . . .   . .       . .       . . . . . .   . . . . . .   . . . . . .
           .   . .   . . .       . .       . .           .         .   . .   . .
 . . . . . .   . .     . .   . . . . . .   . .           . . . . . .   . .     . .
{RESET}"""


def print_banner():
    print(BANNER)
    print(f"{WHITE_BOLD}[1] Snipe 3L{RESET}")
    print(f"{WHITE_BOLD}[2] Snipe 4L{RESET}")
    print(f"{WHITE_BOLD}[3] Snipe 4N (0000-9999){RESET}")
    print(f"{WHITE_BOLD}[4] Snipe 5N (00000-99999){RESET}")
    print(f"{WHITE_BOLD}[5] Sequential From 1000 (1000-9999){RESET}")
    print(f"{WHITE_BOLD}[6] Sequential From 101 (101, 102, 103...){RESET}")


def ensure_output_dir():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_existing_available():
    ensure_output_dir()
    existing = set()
    for txt_file in OUTPUT_DIR.glob("*.txt"):
        if txt_file.name.lower() == "errors.log":
            continue
        try:
            with open(txt_file, "r", encoding="utf-8") as f:
                for line in f:
                    name = line.strip().lower()
                    if name:
                        existing.add(name)
        except OSError:
            continue
    return existing


def get_next_numbered_file(prefix="available"):
    ensure_output_dir()
    num = 1
    while True:
        candidate = OUTPUT_DIR / f"{prefix}_{num}.txt"
        if not candidate.exists():
            candidate.touch(exist_ok=True)
            return candidate
        num += 1


def pause_timer(seconds, label="PAUSED"):
    print(f"\n[{label}] Stopping for {seconds} seconds...")
    time.sleep(seconds)
    PAUSE_EVENT.clear()
    print("[RESUMED] Continuing...\n")


def trigger_pause(seconds, label="PAUSED"):
    if not PAUSE_EVENT.is_set():
        PAUSE_EVENT.set()
        threading.Thread(target=pause_timer, args=(seconds, label), daemon=True).start()


def input_listener():
    while not STOP_EVENT.is_set():
        try:
            line = input()
        except EOFError:
            break
        if STOP_EVENT.is_set():
            break
        key = line.strip()
        if key in PAUSE_DURATIONS and not PAUSE_EVENT.is_set():
            trigger_pause(PAUSE_DURATIONS[key], label="PAUSED")


def wait_if_paused():
    while PAUSE_EVENT.is_set() and not STOP_EVENT.is_set():
        time.sleep(0.1)


def write_batch_file(usernames, output_file):
    with FILE_LOCK:
        ensure_output_dir()
        with open(output_file, "w", encoding="utf-8") as f:
            for name in usernames:
                f.write(f"{name}\n")


def flush_full_batch(batch):
    out_file = get_next_numbered_file("available")
    write_batch_file(batch[:BATCH_SIZE], out_file)
    print(f"\n[BATCH SAVED] Wrote {BATCH_SIZE} available usernames to {out_file}. Continuing loop...\n")
    batch.clear()


def log_error(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}\n"
    with FILE_LOCK:
        ensure_output_dir()
        with open(ERROR_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)


def generate_combinations(length, charset, start_num=0, randomize=True, max_num=None):
    if start_num > 0:
        upper = max_num if max_num is not None else (10 ** length) - 1
        combos = [str(n) for n in range(start_num, upper + 1)]
        if randomize:
            random.shuffle(combos)
        yield from combos
        return

    total = len(charset) ** length

    if total <= 100_000:
        combos = ["".join(tup) for tup in itertools.product(charset, repeat=length)]
        if randomize:
            random.shuffle(combos)
        yield from combos
        return

    seen = set()
    while len(seen) < total:
        candidate = "".join(random.choices(charset, k=length))
        if candidate not in seen:
            seen.add(candidate)
            yield candidate


def parse_mojang_status(response):
    if response.status_code == 404:
        return "available", None
    if response.status_code == 200:
        return "taken", None
    if response.status_code == 429:
        return None, "http_429"
    response.raise_for_status()
    return None, f"unexpected_http_{response.status_code}"


def classify_exception(exc):
    if isinstance(exc, requests.Timeout):
        return "timeout"
    if isinstance(exc, requests.exceptions.ProxyError):
        return "proxy_error"
    if isinstance(exc, requests.exceptions.SSLError):
        return "ssl_error"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "connection_error"
    if isinstance(exc, requests.HTTPError):
        code = exc.response.status_code if exc.response is not None else "unknown"
        return f"http_{code}"
    if isinstance(exc, requests.RequestException):
        return "request_error"
    if isinstance(exc, ValueError):
        return "json_error"
    return type(exc).__name__


def check(session, name, proxy):
    target_url = MOJANG_URL.format(name=name)
    proxy_label = proxy["http"] if proxy else "direct"

    try:
        r = session.get(
            target_url,
            proxies=proxy,
            timeout=5,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        status, reason = parse_mojang_status(r)
        if reason:
            detail = f"name={name} provider=mojang proxy={proxy_label} reason={reason}"
            log_error(detail)
            return None, reason
        return status, None
    except Exception as exc:
        reason = classify_exception(exc)
        detail = f"name={name} provider=mojang proxy={proxy_label} reason={reason} detail={exc}"
        log_error(detail)
        return None, reason


def run_pass(length, charset, batch, seen_available, start_num=0, randomize=True, max_num=None):
    combos = generate_combinations(
        length=length,
        charset=charset,
        start_num=start_num,
        randomize=randomize,
        max_num=max_num,
    )

    proxy_start = random.randrange(len(PROXIES)) if (randomize and PROXIES) else 0

    with requests.Session() as session:
        for idx, name in enumerate(combos):
            wait_if_paused()
            if REQUEST_DELAY_SECONDS > 0:
                time.sleep(REQUEST_DELAY_SECONDS)
            wait_if_paused()

            proxy = PROXIES[(proxy_start + idx) % len(PROXIES)] if PROXIES else None
            status, reason = check(session, name, proxy)

            if status == "available":
                normalized = name.lower()
                if normalized in seen_available:
                    print(f"[DUPLICATE SKIPPED] {name} (already recorded)")
                    continue
                seen_available.add(normalized)
                batch.append(name)
                print(f"[AVAILABLE ({len(batch)}/{BATCH_SIZE})] {name} (mojang)")
                if len(batch) >= BATCH_SIZE:
                    flush_full_batch(batch)
            elif status is not None:
                print(f"[UNAVAILABLE] {name} (mojang: {status})")
            else:
                print(f"[ERROR/NONE] {name} (mojang) -> {reason}")
                if reason == "http_429":
                    trigger_pause(RATE_LIMIT_PAUSE_SECONDS, label="429 RATE LIMIT")
                    wait_if_paused()

    return batch


def start_snipe(length, charset, label, start_num=0, randomize=True, max_num=None):
    listener = threading.Thread(target=input_listener, daemon=True)
    listener.start()
    seen_available = load_existing_available()
    print(f"Folder: {OUTPUT_DIR}")
    print(f"Loaded {len(seen_available)} previously saved username(s) to prevent duplicates.")
    print(f"Tip: Type 1-6 + Enter anytime to pause. 429 triggers a {RATE_LIMIT_PAUSE_SECONDS}s timeout.")

    pass_num = 1
    batch = []

    try:
        while True:
            mode_word = "random" if randomize else "sequential"
            print(f"\n--- Starting {mode_word} {label} pass #{pass_num} ---")
            batch = run_pass(
                length=length,
                charset=charset,
                batch=batch,
                seen_available=seen_available,
                start_num=start_num,
                randomize=randomize,
                max_num=max_num,
            )
            print(f"{label} pass #{pass_num} complete. Current batch: {len(batch)}/{BATCH_SIZE} available.")

            pass_num += 1
            if COOLDOWN_SECONDS > 0:
                print(f"Sleeping {COOLDOWN_SECONDS}s before next pass...")
                time.sleep(COOLDOWN_SECONDS)
    except KeyboardInterrupt:
        STOP_EVENT.set()
        if batch:
            out_file = get_next_numbered_file("available_partial")
            write_batch_file(batch, out_file)
            print(f"\nStopped early by user. Saved {len(batch)} remaining name(s) to {out_file}.")
        else:
            print("\nStopped by user.")


def main():
    print_banner()
    choice = input("Select an option: ").strip()

    if choice == "1":
        start_snipe(length=3, charset=ALPHANUMERIC_CHARSET, label="3L")
    elif choice == "2":
        start_snipe(length=4, charset=ALPHANUMERIC_CHARSET, label="4L")
    elif choice == "3":
        start_snipe(length=4, charset=NUMERIC_CHARSET, label="4N")
    elif choice == "4":
        start_snipe(length=5, charset=NUMERIC_CHARSET, label="5N")
    elif choice == "5":
        start_snipe(length=4, charset=NUMERIC_CHARSET, label="1000-9999", start_num=1000, randomize=False, max_num=9999)
    elif choice == "6":
        start_snipe(length=3, charset=NUMERIC_CHARSET, label="101-999", start_num=101, randomize=False, max_num=999)
    else:
        print("Invalid option.")


if __name__ == "__main__":
    main()
