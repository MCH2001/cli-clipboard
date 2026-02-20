#!/usr/bin/env python3
"""
Lightweight desktop clipboard manager.

Install dependencies:
    pip install pyperclip pynput

Notes:
    - On Linux, pyperclip may require xclip/xsel (platform dependency).
    - This script stores only text clipboard entries (ignores images/non-text).
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from collections import deque
from typing import Callable, Optional

import pyperclip
from pynput import keyboard as pynput_keyboard


MAX_HISTORY = 10
POLL_INTERVAL_SECONDS = 0.5
GUI_REFRESH_MS = 250


class ClipboardHistory:
    """Stores clipboard text history and runs the background polling listener."""

    def __init__(self, maxlen: int = MAX_HISTORY, poll_interval: float = POLL_INTERVAL_SECONDS) -> None:
        self._history: deque[str] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._poll_interval = poll_interval
        self._ignore_until = 0.0
        self._version = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._poll_clipboard_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def suppress_tracking(self, seconds: float) -> None:
        """Temporarily ignore clipboard changes (used during auto-paste)."""
        with self._lock:
            self._ignore_until = max(self._ignore_until, time.time() + seconds)

    def get_snapshot(self) -> list[str]:
        """Newest-first history snapshot."""
        with self._lock:
            return list(reversed(self._history))

    def get_version(self) -> int:
        with self._lock:
            return self._version

    def get_nth_item(self, n: int) -> Optional[str]:
        """
        Return Nth newest item (1-based):
            1 = most recent, 2 = previous, etc.
        """
        with self._lock:
            if n < 1 or n > len(self._history):
                return None
            return self._history[-n]

    def _read_clipboard_text(self) -> Optional[str]:
        try:
            text = pyperclip.paste()
        except pyperclip.PyperclipException:
            return None
        except Exception:
            return None

        if not isinstance(text, str):
            return None

        # Ignore empty/whitespace-only entries.
        if not text.strip():
            return None

        return text

    def _poll_clipboard_loop(self) -> None:
        while not self._stop_event.is_set():
            now = time.time()
            with self._lock:
                ignore = now < self._ignore_until
            if ignore:
                self._stop_event.wait(self._poll_interval)
                continue

            text = self._read_clipboard_text()
            if text is not None:
                with self._lock:
                    latest = self._history[-1] if self._history else None
                    if text != latest:
                        self._history.append(text)
                        self._version += 1

            self._stop_event.wait(self._poll_interval)


class HotkeyListener:
    """Registers global hotkeys for slot pasting and GUI toggle."""

    def __init__(self, history: ClipboardHistory, on_toggle_gui: Callable[[], None]) -> None:
        self._history = history
        self._on_toggle_gui = on_toggle_gui
        self._keyboard_controller = pynput_keyboard.Controller()
        self._listener: Optional[pynput_keyboard.GlobalHotKeys] = None

    def start(self) -> None:
        hotkey_map: dict[str, Callable[[], None]] = {
            "<ctrl>+<shift>+v": self._on_toggle_gui,
        }
        for slot in range(1, 10):
            hotkey_map[f"<ctrl>+<alt>+{slot}"] = self._make_paste_handler(slot)

        self._listener = pynput_keyboard.GlobalHotKeys(hotkey_map)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener.join(timeout=1.0)

    def _make_paste_handler(self, slot: int):
        def handler() -> None:
            threading.Thread(target=self._paste_slot, args=(slot,), daemon=True).start()

        return handler

    def _paste_slot(self, slot: int) -> None:
        text_to_paste = self._history.get_nth_item(slot)
        if text_to_paste is None:
            return

        try:
            original_clipboard = pyperclip.paste()
            if not isinstance(original_clipboard, str):
                original_clipboard = ""
        except Exception:
            original_clipboard = ""

        self._history.suppress_tracking(0.8)
        try:
            pyperclip.copy(text_to_paste)
            time.sleep(0.05)
            with self._keyboard_controller.pressed(pynput_keyboard.Key.ctrl):
                self._keyboard_controller.press("v")
                self._keyboard_controller.release("v")
            time.sleep(0.1)
        except Exception:
            pass
        finally:
            try:
                pyperclip.copy(original_clipboard)
            except Exception:
                pass


class ClipboardGUI:
    """Small borderless always-on-top history window."""

    def __init__(self, root: tk.Tk, history: ClipboardHistory) -> None:
        self._root = root
        self._history = history
        self._visible = False
        self._last_version = -1

        self._root.withdraw()
        self._root.title("Clipboard History")
        self._root.overrideredirect(True)
        self._root.attributes("-topmost", True)
        self._root.configure(bg="#111111")

        container = tk.Frame(self._root, bg="#111111", bd=1, relief="solid")
        container.pack(fill="both", expand=True)

        title = tk.Label(
            container,
            text="Clipboard History",
            bg="#111111",
            fg="#f5f5f5",
            font=("TkDefaultFont", 10, "bold"),
            anchor="w",
            padx=8,
            pady=6,
        )
        title.pack(fill="x")

        self._listbox = tk.Listbox(
            container,
            bg="#171717",
            fg="#f0f0f0",
            selectbackground="#2c2c2c",
            selectforeground="#ffffff",
            highlightthickness=0,
            relief="flat",
            bd=0,
            activestyle="none",
            font=("TkFixedFont", 10),
        )
        self._listbox.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        self._root.bind("<Escape>", self.hide)
        self._root.bind("<FocusOut>", self._on_focus_out)

        self._root.after(GUI_REFRESH_MS, self._periodic_refresh)

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show()

    def show(self) -> None:
        self._position_window()
        self.refresh(force=True)
        self._root.deiconify()
        self._root.lift()
        self._root.focus_force()
        self._visible = True

    def hide(self, _event=None) -> None:
        if not self._visible:
            return
        self._root.withdraw()
        self._visible = False

    def refresh(self, force: bool = False) -> None:
        version = self._history.get_version()
        if not force and version == self._last_version:
            return

        items = self._history.get_snapshot()
        self._listbox.delete(0, tk.END)

        for index in range(1, MAX_HISTORY + 1):
            if index <= len(items):
                text = items[index - 1].replace("\n", " ⏎ ")
                if len(text) > 100:
                    text = text[:97] + "..."
                self._listbox.insert(tk.END, f"{index}. {text}")
            else:
                self._listbox.insert(tk.END, f"{index}.")

        self._last_version = version

    def _position_window(self) -> None:
        width, height = 460, 320
        screen_w = self._root.winfo_screenwidth()
        x = max(0, screen_w - width - 24)
        y = 40
        self._root.geometry(f"{width}x{height}+{x}+{y}")

    def _on_focus_out(self, _event) -> None:
        self._root.after(80, self._hide_if_unfocused)

    def _hide_if_unfocused(self) -> None:
        if self._visible and self._root.focus_displayof() is None:
            self.hide()

    def _periodic_refresh(self) -> None:
        self.refresh(force=False)
        self._root.after(GUI_REFRESH_MS, self._periodic_refresh)


def main() -> None:
    history = ClipboardHistory(maxlen=MAX_HISTORY, poll_interval=POLL_INTERVAL_SECONDS)
    history.start()

    root = tk.Tk()
    gui = ClipboardGUI(root, history)

    hotkeys = HotkeyListener(history, on_toggle_gui=lambda: root.after(0, gui.toggle))
    hotkeys.start()

    def shutdown() -> None:
        hotkeys.stop()
        history.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", shutdown)
    root.bind("<Control-q>", lambda _event: shutdown())

    try:
        root.mainloop()
    finally:
        hotkeys.stop()
        history.stop()


if __name__ == "__main__":
    main()
