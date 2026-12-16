"""Qt pieces for the HandBrake queue: the 'add' dialog and the queue window that runs the jobs."""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass

from PySide6.QtCore import QProcess, QStandardPaths, QStorageInfo, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .handbrake import (CONTAINERS, POLL_SECONDS, STALL_TIMEOUT, Preset, StallDetector, all_presets,
                        build_command, new_log_path, parse_progress, prune_logs, read_cpu_ticks)
from .scanner import MediaFile, human_size, pretty_codec, probe

PSEUDO_FS = {"tmpfs", "devtmpfs", "proc", "sysfs", "cgroup", "cgroup2", "overlay", "squashfs", "efivarfs",
             "fusectl", "debugfs", "tracefs", "configfs", "securityfs", "pstore", "bpf", "autofs", "mqueue",
             "hugetlbfs", "binfmt_misc", "ramfs", "devpts", "nsfs", "fuse.portal", "fuse.gvfsd-fuse"}
SKIP_PREFIXES = ("/sys", "/proc", "/dev", "/run/user", "/run/credentials", "/snap", "/boot", "/var/lib")


def destination_candidates() -> list[tuple[str, str]]:
    """(label, folder) pairs: a 'done' folder on the Video folder and on every writable drive."""
    out: list[tuple[str, str]] = []
    movies = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)
    if movies:
        out.append(("Video folder", os.path.join(movies, "done")))
    seen: set[str] = set()
    for v in QStorageInfo.mountedVolumes():
        root, fs = v.rootPath(), bytes(v.fileSystemType()).decode(errors="replace")
        if (root in seen or root == "/" or fs in PSEUDO_FS or root.startswith(SKIP_PREFIXES)
                or not v.isValid() or not v.isReady() or v.isReadOnly() or not os.access(root, os.W_OK)):
            continue
        seen.add(root)
        out.append((f"{root}   ({fs}, {human_size(v.bytesAvailable())} free)", os.path.join(root, "done")))
    return out


@dataclass
class Options:
    preset: Preset
    container: str
    keep: bool
    dest: str


class AddToQueueDialog(QDialog):
    def __init__(self, files: list[MediaFile], cli: str, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add to HandBrake queue")
        self.setMinimumWidth(780)
        self.cli, self.settings = cli, settings
        self.total = sum(m.size for m in files)
        self.extra_files = [f for f in [str(settings.value("presets_file", ""))] if f]
        self.presets: list[Preset] = []

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b>{len(files):,} videos</b> &nbsp;·&nbsp; {human_size(self.total)} to convert"))

        form = QFormLayout()
        self.preset_box = QComboBox()
        load = QPushButton("Load presets file…")
        load.setToolTip("Pick a presets .json exported from HandBrake if yours aren't listed")
        load.clicked.connect(self.load_presets_file)
        prow = QHBoxLayout()
        prow.addWidget(self.preset_box, 1)
        prow.addWidget(load)
        form.addRow("Preset:", prow)
        self.container = QComboBox()
        self.container.addItems(list(CONTAINERS))
        self.container.setCurrentText(str(settings.value("container", "MKV")))
        form.addRow("Container:", self.container)
        lay.addLayout(form)
        self.keep = QCheckBox("Keep the folder structure under the destination (Show / Season 1 / …)")
        self.keep.setChecked(int(settings.value("keep_structure", 1)) == 1)
        lay.addWidget(self.keep)

        box = QGroupBox("Destination (originals are never touched)")
        grid = QGridLayout(box)
        self.group = QButtonGroup(self)
        for r, (label, path) in enumerate(destination_candidates()):
            radio = QRadioButton(label)
            radio.setProperty("dest", path)
            self.group.addButton(radio)
            where = QLabel(path)
            where.setStyleSheet("color: gray;")
            btn = QPushButton("Create folder")
            radio.setEnabled(os.path.isdir(path))
            btn.setVisible(not os.path.isdir(path))
            btn.clicked.connect(lambda _=False, rd=radio, p=path, b=btn: self.create_folder(rd, p, b))
            grid.addWidget(radio, r, 0)
            grid.addWidget(where, r, 1)
            grid.addWidget(btn, r, 2)
        r = grid.rowCount()
        self.other = QRadioButton("Somewhere else")
        self.other.setEnabled(False)
        self.group.addButton(self.other)
        self.other_label = QLabel("")
        self.other_label.setStyleSheet("color: gray;")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        grid.addWidget(self.other, r, 0)
        grid.addWidget(self.other_label, r, 1)
        grid.addWidget(browse, r, 2)
        grid.setColumnStretch(1, 1)
        lay.addWidget(box)
        self.space = QLabel("")
        lay.addWidget(self.space)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = buttons.button(QDialogButtonBox.Ok)
        self.ok.setText("Add to queue")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        self.group.buttonToggled.connect(lambda *_: self.sync())
        self.fill_presets()
        last = str(settings.value("dest", ""))
        for b in self.group.buttons():
            if b.isEnabled() and b.property("dest") == last:
                b.setChecked(True)
        self.sync()

    def fill_presets(self) -> None:
        self.presets = all_presets(self.cli, self.extra_files)
        self.preset_box.clear()
        self.preset_box.addItems([p.label for p in self.presets])
        last = str(self.settings.value("preset", ""))
        for i, p in enumerate(self.presets):
            if p.label == last:
                self.preset_box.setCurrentIndex(i)

    def load_presets_file(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Choose a HandBrake presets file", os.path.expanduser("~"),
                                           "Presets (*.json)")
        if f:
            self.extra_files = [f]
            self.settings.setValue("presets_file", f)
            self.fill_presets()

    def create_folder(self, radio: QRadioButton, path: str, btn: QPushButton) -> None:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Create folder", f"Couldn't create\n{path}\n\n{e}")
            return
        radio.setEnabled(True)
        btn.setVisible(False)
        radio.setChecked(True)

    def browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose destination folder", os.path.expanduser("~"))
        if d:
            self.other.setProperty("dest", d)
            self.other_label.setText(d)
            self.other.setEnabled(True)
            self.other.setChecked(True)

    def dest(self) -> str:
        b = self.group.checkedButton()
        return str(b.property("dest") or "") if b else ""

    def sync(self) -> None:
        d = self.dest()
        self.ok.setEnabled(bool(d) and bool(self.presets))
        if d:
            free = shutil.disk_usage(d).free
            low = free < self.total * 0.5
            self.space.setText(f"Free space there: <b>{human_size(free)}</b>"
                               + (" &nbsp; <span style='color:#d64545'>⚠ might not fit this batch</span>" if low else ""))
        else:
            self.space.setText("Pick a destination (use Create folder next to a drive to make its “done” folder).")

    def options(self) -> Options:
        opts = Options(self.presets[self.preset_box.currentIndex()], self.container.currentText(),
                       self.keep.isChecked(), self.dest())
        self.settings.setValue("preset", opts.preset.label)
        self.settings.setValue("container", opts.container)
        self.settings.setValue("keep_structure", 1 if opts.keep else 0)
        self.settings.setValue("dest", opts.dest)
        return opts


@dataclass
class Job:
    src: str
    dst: str
    size: int
    preset: str
    container: str
    presets_file: str | None
    status: str = "Waiting"      # Waiting, Encoding, Done, Failed, Skipped, Cancelled
    percent: float = 0.0
    eta: int | None = None
    note: str = ""
    log_path: str = ""


def fmt_eta(s: int | None) -> str:
    if s is None:
        return ""
    h, rem = divmod(s, 3600)
    return f" · ETA {h}h {rem // 60:02d}m" if h else f" · ETA {rem // 60}m {rem % 60:02d}s"


class QueueWindow(QWidget):
    changed = Signal()
    COLORS = {"Done": QColor("#2e9e5b"), "Failed": QColor("#d64545"), "Cancelled": QColor("#d99a1e"),
              "Skipped": QColor("#8a8a8a")}

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("HandBrake queue")
        self.resize(1150, 680)
        self.cli = ""
        self.jobs: list[Job] = []
        self.proc: QProcess | None = None
        self.current: Job | None = None
        self.running = self.stop_after = self.cancelling = self._allow_close = False
        self.stalled = False
        self.detector: StallDetector | None = None
        self.output_seen = False
        self.log_file = None
        self.watchdog = QTimer(self)
        self.watchdog.setInterval(POLL_SECONDS * 1000)
        self.watchdog.timeout.connect(self.check_stall)

        self.overall = QLabel("Queue is empty.")
        self.overall.setStyleSheet("font-size: 15px; padding: 4px 2px;")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["File", "Size", "Status", "Result"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 210)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1500)
        self.log.setMaximumHeight(150)
        self.log.setPlaceholderText("HandBrake output appears here while encoding.")

        self.start_btn = QPushButton("Start queue")
        self.stop_btn = QPushButton("Stop after current file")
        self.cancel_btn = QPushButton("Cancel current file")
        self.retry_btn = QPushButton("Retry failed / cancelled")
        self.remove_btn = QPushButton("Remove selected")
        self.clear_btn = QPushButton("Remove finished")
        self.start_btn.clicked.connect(self.start)
        self.stop_btn.clicked.connect(self.stop_after_current)
        self.cancel_btn.clicked.connect(self.cancel_current)
        self.retry_btn.clicked.connect(self.retry)
        self.remove_btn.clicked.connect(self.remove_selected)
        self.clear_btn.clicked.connect(self.remove_finished)
        row = QHBoxLayout()
        for b in (self.start_btn, self.stop_btn, self.cancel_btn, self.retry_btn, self.remove_btn, self.clear_btn):
            row.addWidget(b)
        lay = QVBoxLayout(self)
        for w in (self.overall, self.bar):
            lay.addWidget(w)
        lay.addLayout(row)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.log)
        self.sync()

    # ---- queue management -------------------------------------------------
    def add_jobs(self, jobs: list[Job]) -> None:
        self.jobs += jobs
        self.rebuild()

    def pending(self) -> int:
        return sum(1 for j in self.jobs if j.status in ("Waiting", "Encoding"))

    def is_running(self) -> bool:
        return self.current is not None

    def rebuild(self) -> None:
        self.table.setRowCount(len(self.jobs))
        for i in range(len(self.jobs)):
            self.refresh_row(i)
        self.sync()

    def refresh_row(self, i: int) -> None:
        j = self.jobs[i]
        status = f"Encoding {j.percent:.1f}%{fmt_eta(j.eta)}" if j.status == "Encoding" else j.status
        cells = [os.path.basename(j.src), human_size(j.size), status, j.note]
        for c, text in enumerate(cells):
            it = self.table.item(i, c)
            if it is None:
                it = QTableWidgetItem()
                self.table.setItem(i, c, it)
            it.setText(text)
            it.setToolTip(f"{j.src}\n→ {j.dst}" if c == 0 else (f"Log: {j.log_path}" if c == 3 and j.log_path else ""))
            if c == 1:
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if c == 2 and j.status in self.COLORS:
                it.setForeground(self.COLORS[j.status])
        if j.status == "Encoding":
            self.table.scrollToItem(self.table.item(i, 0))
        self.sync()

    def sync(self) -> None:
        total = sum(j.size for j in self.jobs)
        done = sum(j.size for j in self.jobs if j.status in ("Done", "Skipped"))
        if self.current:
            done += self.current.size * self.current.percent / 100
        n_done = sum(1 for j in self.jobs if j.status == "Done")
        n_bad = sum(1 for j in self.jobs if j.status in ("Failed", "Cancelled"))
        if self.jobs:
            msg = f"<b>{n_done:,}</b> of {len(self.jobs):,} done" + (f" &nbsp;·&nbsp; <span style='color:#d64545'>{n_bad} failed/cancelled</span>" if n_bad else "")
            msg += f" &nbsp;·&nbsp; {human_size(done)} of {human_size(total)} processed"
            if self.stop_after and self.current:
                msg += " &nbsp;·&nbsp; <b>will stop after this file</b>"
            self.overall.setText(msg)
            self.bar.setValue(int(done / total * 1000) if total else 0)
        else:
            self.overall.setText("Queue is empty.")
            self.bar.setValue(0)
        waiting = any(j.status == "Waiting" for j in self.jobs)
        self.start_btn.setEnabled(not self.running and waiting)
        self.stop_btn.setEnabled(self.current is not None and not self.stop_after)
        self.cancel_btn.setEnabled(self.current is not None)
        self.retry_btn.setEnabled(any(j.status in ("Failed", "Cancelled") for j in self.jobs))
        self.clear_btn.setEnabled(any(j.status in ("Done", "Skipped") for j in self.jobs))
        self.remove_btn.setEnabled(bool(self.table.selectedItems()))
        self.changed.emit()

    def retry(self) -> None:
        for j in self.jobs:
            if j.status in ("Failed", "Cancelled"):
                j.status, j.percent, j.note = "Waiting", 0.0, ""
        self.rebuild()

    def remove_finished(self) -> None:
        self.jobs = [j for j in self.jobs if j.status not in ("Done", "Skipped")]
        self.rebuild()

    def remove_selected(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        self.jobs = [j for i, j in enumerate(self.jobs) if i not in rows or j.status == "Encoding"]
        self.rebuild()

    # ---- running ------------------------------------------------------------
    def start(self) -> None:
        if self.running:
            return
        self.running, self.stop_after = True, False
        self.sync()
        if self.current is None:
            self.next_job()

    def stop_after_current(self) -> None:
        self.stop_after = True
        self.sync()

    def cancel_current(self) -> None:
        if self.proc and self.current:
            self.cancelling, self.running = True, False
            self.proc.terminate()
            QTimer.singleShot(8000, self.force_kill)

    def force_kill(self) -> None:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()

    def next_job(self) -> None:
        while self.running and not self.stop_after:
            job = next((j for j in self.jobs if j.status == "Waiting"), None)
            if job is None:
                break
            i = self.jobs.index(job)
            if os.path.exists(job.dst):
                job.status, job.note = "Skipped", "output file already exists"
            elif not os.path.exists(job.src):
                job.status, job.note = "Failed", "source file is missing"
            else:
                try:
                    os.makedirs(os.path.dirname(job.dst), exist_ok=True)
                except OSError as e:
                    job.status, job.note = "Failed", str(e)
                else:
                    self.launch(job, i)
                    return
            self.refresh_row(i)
        self.running = False
        self.sync()

    def launch(self, job: Job, i: int) -> None:
        cmd = build_command(self.cli, job.src, job.dst + ".part", job.preset, job.container, job.presets_file)
        job.status, job.percent, job.eta, job.note = "Encoding", 0.0, None, ""
        self.current, self.cancelling, self.stalled = job, False, False
        self.log.appendPlainText(f"\n=== {os.path.basename(job.src)} ===")
        self.open_log(job, cmd)
        self.detector, self.output_seen = StallDetector(time.monotonic()), False
        self.watchdog.start()
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.errorOccurred.connect(self.on_error)
        self.proc.start(cmd[0], cmd[1:])
        self.refresh_row(i)

    # ---- logging and the stall watchdog ----------------------------------------------
    def open_log(self, job: Job, cmd: list[str]) -> None:
        self.close_log()
        try:
            path = new_log_path(job.src)
            self.log_file = open(path, "w", encoding="utf-8")
            job.log_path = str(path)
            self.log_file.write("$ " + " ".join(cmd) + "\n")
            self.log_file.flush()
            prune_logs()
        except OSError:
            self.log_file = None

    def write_log(self, text: str) -> None:
        if self.log_file:
            try:
                self.log_file.write(text + "\n")
                self.log_file.flush()
            except OSError:
                self.close_log()

    def close_log(self) -> None:
        if self.log_file:
            try:
                self.log_file.close()
            except OSError:
                pass
            self.log_file = None

    def check_stall(self) -> None:
        job, proc = self.current, self.proc
        if not (job and proc and self.detector) or proc.state() != QProcess.Running or self.cancelling:
            return
        try:
            size = os.path.getsize(job.dst + ".part")
        except OSError:
            size = None
        seen, self.output_seen = self.output_seen, False
        if self.detector.poll(time.monotonic(), seen, read_cpu_ticks(int(proc.processId())), size):
            self.stalled = True
            self.watchdog.stop()
            msg = (f"[watchdog] no output, no CPU use and no file growth for {STALL_TIMEOUT // 60} min "
                   f"at {job.percent:.1f}% - HandBrake is frozen, killing it")
            self.log.appendPlainText(msg)
            self.write_log(msg)
            proc.kill()

    def on_output(self) -> None:
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        info = parse_progress(data)
        lines = [ln for ln in re.split(r"[\r\n]+", data) if ln.strip() and "Encoding: task" not in ln]
        # HandBrakeCLI keeps repeating its progress line even when frozen, so that alone isn't a sign
        # of life: only real log lines or a progress percentage that actually moved count.
        if lines or (info and self.current and info[0] != self.current.percent):
            self.output_seen = True
        if info and self.current:
            self.current.percent, fps, self.current.eta = info
            self.current.note = f"{fps:.0f} fps average" if fps else ""
            self.refresh_row(self.jobs.index(self.current))
        for line in lines:
            self.log.appendPlainText(line.rstrip())
            self.write_log(line.rstrip())

    def on_error(self, err) -> None:
        if err == QProcess.FailedToStart and self.current:
            self.finish("Failed", "couldn't start HandBrakeCLI")

    def on_finished(self, code: int, _status) -> None:
        job = self.current
        if not job:
            return
        part = job.dst + ".part"
        if self.stalled:
            self.finish("Failed", f"froze at {job.percent:.0f}% - killed after {STALL_TIMEOUT // 60} min "
                                  f"of silence (retry later; log saved)")
        elif self.cancelling:
            self.finish("Cancelled", "cancelled by you")
        elif code == 0 and os.path.exists(part):
            try:
                os.replace(part, job.dst)
                out = os.path.getsize(job.dst)
                codec = pretty_codec(probe(job.dst)[0])
                change = 100 * (1 - out / job.size) if job.size else 0
                saved = f"{abs(change):.0f}% {'smaller' if change >= 0 else 'larger'}"
                self.finish("Done", f"{human_size(job.size)} → {human_size(out)}  ({saved})  ·  {codec}")
            except OSError as e:
                self.finish("Failed", f"couldn't finalize output: {e}")
        else:
            self.finish("Failed", f"HandBrake exited with code {code} (see log below)")

    def finish(self, status: str, note: str) -> None:
        job, self.current = self.current, None
        self.watchdog.stop()
        self.write_log(f"[scout] {status}: {note}")
        self.close_log()
        if job:
            job.status, job.note, job.percent, job.eta = status, note, 100.0 if status == "Done" else 0.0, None
            if status != "Done":
                try:
                    os.remove(job.dst + ".part")
                except OSError:
                    pass
            self.refresh_row(self.jobs.index(job))
        QTimer.singleShot(0, self.next_job)

    def shutdown(self) -> None:
        self.running, self.cancelling, self._allow_close = False, True, True
        self.watchdog.stop()
        self.close_log()
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(3000)
        if self.current:
            try:
                os.remove(self.current.dst + ".part")
            except OSError:
                pass

    def closeEvent(self, event) -> None:
        if self._allow_close:
            event.accept()
        else:
            event.ignore()
            self.hide()
