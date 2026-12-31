#!/usr/bin/env python3
# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
"""Window for scanbook.sh. Needs: sudo apt install python3-tk

This only collects settings and passes them to scanbook.sh, which does the
scanning. Clicking Scan or Finish types Enter or d into the script for you.
"""
import os
import queue
import re
import signal
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

BIN = Path(__file__).resolve().parent
LIBRARY = BIN.parent / "library"
FORMATS = {"PDF": "pdf", "JPG images": "jpg", "PNG images (lossless)": "png"}
COLORS = {"Color": "color", "Grayscale": "gray", "Black and white": "bw"}
SIDES = {"Both sides": "2", "One side": "1"}
LENGTHS = {"Up to 14 inches": "", "Up to 18 inches": "460", "Up to 34 inches": "860"}
ROTATIONS = {"None": "0", "Fed sideways": "1", "Fed sideways, other way up": "-1"}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Scanbook")
        self.proc = None
        self.lines = queue.Queue()
        self.found = queue.Queue()
        self.stopping = False

        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        self.name = tk.StringVar()
        self.format = tk.StringVar(value="PDF")
        self.color = tk.StringVar(value="Color")
        self.sides = tk.StringVar(value="Both sides")
        self.exact = tk.StringVar()
        self.length = tk.StringVar(value="Up to 14 inches")
        self.rotate = tk.StringVar(value="None")
        self.faceup = tk.BooleanVar(value=True)

        self.inputs = []
        self.device = tk.StringVar(value="Searching...")
        ttk.Label(f, text="Scanner").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        d = ttk.Frame(f)
        d.grid(row=0, column=1, sticky="ew", pady=3)
        d.columnconfigure(0, weight=1)
        self.device_box = ttk.Combobox(d, textvariable=self.device, state="readonly")
        self.device_box.grid(row=0, column=0, sticky="ew")
        self.search_btn = ttk.Button(d, text="Search again", command=self.search)
        self.search_btn.grid(row=0, column=1, padx=(6, 0))
        entry = ttk.Entry(f, textvariable=self.name)
        self.row(f, 1, "Name (blank = date)", entry)
        for i, (label, var, choices) in enumerate([
            ("Save as", self.format, FORMATS),
            ("Color", self.color, COLORS),
            ("Sides", self.sides, SIDES),
            ("Longest sheet", self.length, LENGTHS),
            ("Rotate (PDF only)", self.rotate, ROTATIONS),
        ], start=2):
            self.row(f, i, label, ttk.Combobox(
                f, textvariable=var, values=list(choices), state="readonly", width=28))
        self.row(f, 7, "Exact size (optional)", ttk.Entry(f, textvariable=self.exact))
        ttk.Label(f, text="Inches, width x length as fed, e.g. 6.3 x 17.  Blank = auto-crop.").grid(
            row=8, column=1, sticky="w")
        self.row(f, 9, "", ttk.Checkbutton(f, text="Sheets are face up", variable=self.faceup))

        b = ttk.Frame(f)
        b.grid(row=10, column=0, columnspan=2, sticky="ew", pady=8)
        self.start_btn = ttk.Button(b, text="New book", command=self.start)
        self.scan_btn = ttk.Button(b, text="Scan", command=lambda: self.send(""))
        self.done_btn = ttk.Button(b, text="Finish", command=lambda: self.send("d"))
        self.cancel_btn = ttk.Button(b, text="Cancel", command=self.cancel)
        open_btn = ttk.Button(b, text="Open library", command=self.open_library)
        for w in (self.start_btn, self.scan_btn, self.done_btn, self.cancel_btn, open_btn):
            w.pack(side="left", padx=(0, 6))

        self.log = tk.Text(f, height=12, width=72, wrap="word", state="disabled")
        self.log.grid(row=11, column=0, columnspan=2, sticky="nsew")
        f.rowconfigure(11, weight=1)

        self.devices = []
        self.set_state("idle")
        self.search()
        signal.signal(signal.SIGINT, self.on_ctrl_c)
        self.protocol("WM_DELETE_WINDOW", self.close)
        entry.focus()
        self.after(100, self.pump)

    def row(self, parent, r, label, widget):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", padx=(0, 10), pady=3)
        widget.grid(row=r, column=1, sticky="ew", pady=3)
        self.inputs.append(widget)

    def set_state(self, state):
        """idle: no book open.  ready: waiting for a load.  busy: working."""
        def on(widget, yes):
            widget.state(["!disabled" if yes else "disabled"])
        on(self.start_btn, state == "idle" and bool(self.devices))
        on(self.search_btn, state == "idle")
        on(self.device_box, state == "idle" and bool(self.devices))
        on(self.scan_btn, state == "ready")
        on(self.done_btn, state == "ready")
        on(self.cancel_btn, state != "idle")
        for w in self.inputs:
            on(w, state == "idle")

    def say(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def search(self):
        """Look for scanners in the background so the window stays usable."""
        self.devices = []
        self.device.set("Searching...")
        self.set_state("idle")
        self.search_btn.state(["disabled"])

        def work():
            try:
                out = subprocess.run([str(BIN / "scanbook.sh"), "--list"], text=True,
                                     capture_output=True, stdin=subprocess.DEVNULL,
                                     timeout=60).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            self.found.put(out.splitlines())
        threading.Thread(target=work, daemon=True).start()

    def show_devices(self, devices):
        self.devices = devices
        self.device_box.configure(values=devices)
        self.device.set(devices[0] if devices else "None found")
        if not devices:
            self.say("No ScanSnap found. Open its lid, check the USB cable, then click Search again.")
        self.set_state("idle")

    def on_ctrl_c(self, *_):
        self.stopping = True   # pump() does the actual closing

    def page_size(self):
        """Return (W, H) in mm as strings. W is blank for auto-crop."""
        text = self.exact.get().strip()
        if not text:
            return "", LENGTHS[self.length.get()]
        m = re.fullmatch(r"([\d.]+)\s*[xX,]\s*([\d.]+)", text)
        w, h = (float(m[1]), float(m[2])) if m else (0, 0)
        if not (2 <= w <= 8.7 and 2 <= h <= 34):
            raise ValueError
        return f"{w * 25.4:.1f}", f"{h * 25.4:.1f}"

    def start(self):
        try:
            width, height = self.page_size()
        except ValueError:
            messagebox.showerror("Scanbook", "Exact size should look like 6.3 x 17.\n"
                                 "Width goes first and can't be over 8.7 inches.")
            return
        env = dict(
            os.environ, BUTTON="1", DEV=self.device.get(),
            FORMAT=FORMATS[self.format.get()],
            MODE=COLORS[self.color.get()], SIDES=SIDES[self.sides.get()],
            W=width, H=height,
            ROTATE=ROTATIONS[self.rotate.get()],
            FACEDOWN="" if self.faceup.get() else "1")
        name = self.name.get().strip() or time.strftime("%Y-%m-%d_%H%M%S")
        try:
            self.proc = subprocess.Popen(
                [str(BIN / "scanbook.sh"), name], env=env, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            messagebox.showerror("Scanbook", f"Couldn't start scanbook.sh:\n{e}")
            return
        self.say(f"--- {name} ---")
        self.set_state("busy")
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()

    def read(self, proc):
        # Runs in a thread so the window doesn't freeze while scanning.
        for line in proc.stdout:
            self.lines.put(line.rstrip("\n"))
        proc.wait()
        self.lines.put(None)

    def pump(self):
        if self.stopping:
            self.cancel()
            self.destroy()
            return
        if not self.found.empty():
            self.show_devices(self.found.get())
        while not self.lines.empty():
            line = self.lines.get()
            if line is None:
                self.proc = None
                self.name.set("")
                self.set_state("idle")
            elif line.startswith("Load sheets"):
                self.say("Ready: load sheets, then press the scanner button or click Scan.")
                self.set_state("ready")
            elif line.startswith("Scanning"):
                self.say(line)
                self.set_state("busy")
            else:
                self.say(line)
        self.after(100, self.pump)

    def send(self, text):
        try:
            self.proc.stdin.write(text + "\n")
            self.proc.stdin.flush()
            self.set_state("busy")
        except (AttributeError, OSError):
            pass

    def cancel(self):
        if self.proc:
            self.say("Cancelling. Any pages already scanned stay in the library.")
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def open_library(self):
        LIBRARY.mkdir(exist_ok=True)
        subprocess.Popen(["xdg-open", str(LIBRARY)])

    def close(self):
        if self.proc and not messagebox.askyesno("Scanbook", "A book is still open. Cancel it and quit?"):
            return
        self.cancel()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
