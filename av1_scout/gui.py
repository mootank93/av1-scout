"""Qt GUI for av1-scout: scan a folder, browse folder stats, see what still needs converting."""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel,
                               QInputDialog, QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .handbrake import find_cli, output_path, unique_output
from .queue_ui import AddToQueueDialog, Job, QueueWindow
from .scanner import NON_CONVERTIBLE, FolderStats, MediaFile, ScanResult, human_size, pretty_codec, scan

HEADERS = ["Name", "Size", "To convert", "Files", "Videos", "AV1 %", "Modified", "Codecs", "Add"]
WIDTHS = [460, 95, 95, 65, 65, 65, 130]
COL_CHECK = 8                         # logical column of the checkbox, moved to the far left
ROLE_CONV = Qt.UserRole + 3           # bytes of non-AV1 video this row would add to a batch
GIB = 1024 ** 3
BATCH_LABELS = ["No limit", "100 GB", "250 GB", "500 GB", "1 TB", "2 TB", "5 TB", "10 TB", "Custom…"]
BATCH_VALUES = [None, 100 * GIB, 250 * GIB, 500 * GIB, 1024 * GIB, 2048 * GIB, 5120 * GIB, 10240 * GIB, "custom"]
ROLE_PATH = Qt.UserRole + 1
ROLE_KIND = Qt.UserRole + 2          # "dir", "file" or "ph" (lazy-load placeholder)
GREEN, AMBER, RED = QColor("#2e9e5b"), QColor("#d99a1e"), QColor("#d64545")


def fmt_time(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class Item(QTreeWidgetItem):
    """Sorts numerically using UserRole data where a column has it, else by text."""
    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        col = tree.sortColumn() if tree else 0
        a, b = self.data(col, Qt.UserRole), other.data(col, Qt.UserRole)
        if a is not None and b is not None:
            return a < b
        return self.text(col).lower() < other.text(col).lower()


class ScanThread(QThread):
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, root: str, workers: int):
        super().__init__()
        self.root, self.workers, self.cancelled = root, workers, False

    def cancel(self) -> None:
        self.cancelled = True

    def run(self) -> None:
        def prog(d: int, t: int) -> None:
            if d == 0 or d == t or d % 10 == 0:
                self.progress.emit(d, t)
        try:
            self.done.emit(scan(self.root, self.workers, True, prog, lambda: self.cancelled))
        except Exception as e:  # report instead of dying silently in the thread
            self.failed.emit(str(e))


class MainWindow(QMainWindow):
    def __init__(self, path: str = ""):
        super().__init__()
        self.setWindowTitle("AV1 Scout")
        self.resize(1400, 800)
        self.settings = QSettings("av1-scout", "av1-scout")
        self.result: ScanResult | None = None
        self.children: dict[str, list[str]] = {}
        self.files_by_dir: dict[str, list[MediaFile]] = {}
        self.worker: ScanThread | None = None
        self.t0 = 0.0
        self.checked: dict[str, str] = {}      # path -> "dir" | "file"
        self._dirs: set[str] = set()           # the checked folders, for fast ancestor lookups
        self.queue_win: QueueWindow | None = None
        self._refreshing = False
        self.custom_bytes = int(self.settings.value("custom_bytes", 750 * GIB))
        self._last_batch = int(self.settings.value("batch_idx", 4))   # default: 1 TB

        self.path = QLineEdit(path or str(self.settings.value("last_path", "")))
        self.path.setPlaceholderText("Folder or drive to scan, e.g. /mnt/Shows")
        self.path.returnPressed.connect(self.start_scan)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        self.workers = QSpinBox()
        self.workers.setRange(1, 64)
        self.workers.setValue(16)
        self.workers.setPrefix("probes: ")
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.clicked.connect(self.start_scan)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_scan)
        row1 = QHBoxLayout()
        row1.addWidget(self.path, 1)
        for w in (browse, self.workers, self.scan_btn, self.cancel_btn):
            row1.addWidget(w)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search folders by name (any depth)…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.populate)
        self.only_conv = QCheckBox("Only folders with non-AV1 video")
        self.hide_hidden = QCheckBox("Hide hidden folders (.Trash etc.)")
        self.hide_hidden.setChecked(True)
        self.only_conv.toggled.connect(self.populate)
        self.hide_hidden.toggled.connect(self.populate)
        row2 = QHBoxLayout()
        row2.addWidget(self.search, 1)
        row2.addWidget(self.only_conv)
        row2.addWidget(self.hide_hidden)

        self.batch_combo = QComboBox()
        self.batch_combo.addItems(BATCH_LABELS)
        self.batch_combo.setMinimumWidth(150)
        if BATCH_VALUES[self._last_batch] == "custom":
            self.batch_combo.setItemText(self._last_batch, f"Custom: {human_size(self.custom_bytes)}")
        self.batch_combo.setCurrentIndex(self._last_batch)
        self.batch_combo.activated.connect(self.on_batch_activated)
        self.meter = QProgressBar()
        self.meter.setRange(0, 1000)
        self.meter.setAlignment(Qt.AlignCenter)
        self.meter.setMinimumHeight(24)
        clear = QPushButton("Clear checks")
        clear.clicked.connect(self.clear_checks)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("<b>Batch size:</b>"))
        row3.addWidget(self.batch_combo)
        row3.addWidget(self.meter, 1)
        row3.addWidget(clear)
        self.selection = QLabel()
        self.warning = QLabel()
        self.warning.setStyleSheet("color: #d64545; font-weight: bold; font-size: 14px;")
        row4 = QHBoxLayout()
        row4.addWidget(self.selection, 1)
        row4.addWidget(self.warning)
        self.add_btn = QPushButton("Add checked to HandBrake queue…")
        self.add_btn.clicked.connect(self.add_to_queue)
        self.show_queue_btn = QPushButton("Show queue")
        self.show_queue_btn.clicked.connect(self.show_queue)
        row4.addWidget(self.add_btn)
        row4.addWidget(self.show_queue_btn)

        self.summary = QLabel("Pick a folder and press Scan.")
        self.summary.setStyleSheet("font-size: 15px; padding: 6px 2px;")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setVisible(False)          # only shown while a scan runs
        self.status = QLabel("")

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(HEADERS)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        for i, w in enumerate(WIDTHS):
            self.tree.setColumnWidth(i, w)
        self.tree.sortByColumn(1, Qt.DescendingOrder)
        self.tree.setSortingEnabled(True)
        self.tree.itemExpanded.connect(self.on_expand)
        self.tree.itemChanged.connect(self.on_item_changed)
        self.tree.setColumnWidth(COL_CHECK, 48)
        self.tree.header().moveSection(COL_CHECK, 0)
        self.tree.headerItem().setToolTip(COL_CHECK, "Tick folders or files to add them to the HandBrake batch")
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.context_menu)

        box = QVBoxLayout()
        for w in (row1, row2, self.summary, row3, row4, self.bar, self.status, self.tree):
            box.addLayout(w) if isinstance(w, QHBoxLayout) else box.addWidget(w)
        self.tree.setMinimumHeight(300)
        central = QWidget()
        central.setLayout(box)
        self.setCentralWidget(central)
        self.update_batch()

    # ---- scanning -------------------------------------------------------
    def browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose folder to scan", self.path.text() or "/")
        if d:
            self.path.setText(d)

    def start_scan(self) -> None:
        root = self.path.text().strip()
        if not os.path.isdir(root):
            QMessageBox.warning(self, "AV1 Scout", f"Not a folder:\n{root}")
            return
        if self.worker and self.worker.isRunning():
            return
        self.settings.setValue("last_path", root)
        self.worker = ScanThread(root, self.workers.value())
        self.worker.progress.connect(self.on_progress)
        self.worker.done.connect(self.on_done)
        self.worker.failed.connect(self.on_failed)
        self.bar.setRange(0, 0)
        self.bar.setVisible(True)
        self.status.setText("Walking folders…")
        self.scan_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.worker.start()

    def cancel_scan(self) -> None:
        if self.worker:
            self.worker.cancel()
            self.status.setText("Cancelling… finishing the probes already running")

    def finish_ui(self) -> None:
        self.bar.setVisible(False)
        self.scan_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)

    def on_progress(self, done: int, total: int) -> None:
        if total == 0:
            self.status.setText("Nothing new to probe, using cached results…")
            return
        if done == 0:
            self.t0 = time.time()
            self.bar.setRange(0, total)
        self.bar.setValue(done)
        msg = f"Probing {done:,} / {total:,} new or changed files"
        if done >= 20:
            eta = (time.time() - self.t0) / done * (total - done)
            msg += f"  —  about {int(eta // 60)}m {int(eta % 60)}s left"
        self.status.setText(msg)

    def on_failed(self, err: str) -> None:
        self.finish_ui()
        self.status.setText("")
        QMessageBox.critical(self, "AV1 Scout", f"Scan failed:\n{err}")

    def on_done(self, res: ScanResult) -> None:
        self.finish_ui()
        self.result = res
        self.children = defaultdict(list)
        for p in res.folders:
            if p != res.root:
                self.children[os.path.dirname(p)].append(p)
        self.files_by_dir = defaultdict(list)
        for m in res.media:
            self.files_by_dir[os.path.dirname(m.path)].append(m)
        t = res.folders[res.root]
        av1 = t.codecs.get("av1", 0)
        pct = 100 * av1 / t.media if t.media else 0
        partial = "  (partial: scan was cancelled)" if self.worker and self.worker.cancelled else ""
        self.summary.setText(
            f"<b>{human_size(t.size)}</b> total &nbsp;·&nbsp; {t.media:,} videos &nbsp;·&nbsp; "
            f"<b>{av1:,}</b> AV1 ({pct:.0f}%) &nbsp;·&nbsp; "
            f"<b>{human_size(t.non_av1_size)}</b> of non-AV1 video left to convert{partial}")
        self.status.setText("Done. Click a column header to sort, expand a folder to drill down, right-click for options.")
        paths = {m.path for m in res.media}
        self.checked = {p: k for p, k in self.checked.items()
                        if (k == "dir" and p in res.folders) or (k == "file" and p in paths)}
        self._dirs = {p for p, k in self.checked.items() if k == "dir"}
        self.populate()
        self.update_batch()

    # ---- tree building --------------------------------------------------
    def visible(self, st: FolderStats) -> bool:
        root = self.result.root
        if st.path != root and self.hide_hidden.isChecked():
            if any(part.startswith(".") for part in os.path.relpath(st.path, root).split(os.sep)):
                return False
        return not (self.only_conv.isChecked() and st.non_av1_size == 0)

    def folder_item(self, st: FolderStats, label: str) -> Item:
        av1 = st.codecs.get("av1", 0)
        pct = 100.0 * av1 / st.media if st.media else -1.0
        it = Item([label, human_size(st.size), human_size(st.non_av1_size) if st.non_av1_size else "—",
                   f"{st.files:,}", f"{st.media:,}", f"{pct:.0f}%" if st.media else "—",
                   fmt_time(st.modified), st.codec_summary()])
        for col, val in {1: st.size, 2: st.non_av1_size, 3: st.files, 4: st.media, 5: pct, 6: st.modified}.items():
            it.setData(col, Qt.UserRole, val)
        it.setData(0, ROLE_PATH, st.path)
        it.setData(0, ROLE_KIND, "dir")
        it.setToolTip(0, st.path)
        self.style_row(it, pct if st.media else None)
        it.setData(0, ROLE_CONV, st.non_av1_size)
        self.apply_check(it)
        if st.path in self.children or st.path in self.files_by_dir:
            ph = QTreeWidgetItem(["…"])
            ph.setData(0, ROLE_KIND, "ph")
            it.addChild(ph)
        return it

    def file_item(self, m: MediaFile) -> Item:
        conv = m.codec not in NON_CONVERTIBLE
        codec = pretty_codec(m.codec) + (f"  {m.width}x{m.height}" if m.width else "")
        it = Item([os.path.basename(m.path), human_size(m.size), human_size(m.size) if conv else "—",
                   "", "", "AV1 ✓" if m.codec == "av1" else "", fmt_time(m.mtime_ns / 1e9), codec])
        it.setData(1, Qt.UserRole, m.size)
        it.setData(2, Qt.UserRole, m.size if conv else 0)
        it.setData(6, Qt.UserRole, m.mtime_ns / 1e9)
        it.setData(0, ROLE_PATH, m.path)
        it.setData(0, ROLE_KIND, "file")
        it.setToolTip(0, m.path)
        self.style_row(it, 100.0 if m.codec == "av1" else None)
        it.setData(0, ROLE_CONV, m.size if conv else 0)
        self.apply_check(it)
        return it

    @staticmethod
    def style_row(it: Item, pct: float | None) -> None:
        for c in range(1, 7):
            it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        if pct is not None:
            it.setForeground(5, GREEN if pct >= 100 else RED if pct <= 0 else AMBER)

    def fill_children(self, item: QTreeWidgetItem, path: str) -> None:
        while item.childCount() and item.child(0).data(0, ROLE_KIND) == "ph":
            item.takeChild(0)
        folders = self.result.folders
        kids = [self.folder_item(folders[c], os.path.basename(c))
                for c in self.children.get(path, []) if self.visible(folders[c])]
        files = self.files_by_dir.get(path, [])
        if self.only_conv.isChecked():
            files = [m for m in files if m.codec not in NON_CONVERTIBLE]
        kids += [self.file_item(m) for m in files]
        item.addChildren(kids)

    def on_expand(self, item: QTreeWidgetItem) -> None:
        if item.childCount() and item.child(0).data(0, ROLE_KIND) == "ph":
            self.tree.setSortingEnabled(False)
            self.fill_children(item, item.data(0, ROLE_PATH))
            self.tree.setSortingEnabled(True)

    def populate(self) -> None:
        if not self.result:
            return
        res, q = self.result, self.search.text().strip().lower()
        self.tree.clear()
        self.tree.setSortingEnabled(False)
        if q:
            hits = [st for p, st in res.folders.items()
                    if p != res.root and q in os.path.relpath(p, res.root).lower() and self.visible(st)]
            hits.sort(key=lambda s: s.size, reverse=True)
            for st in hits[:2000]:
                self.tree.addTopLevelItem(self.folder_item(st, os.path.relpath(st.path, res.root)))
            self.status.setText(f"{len(hits):,} folders match" + (" (showing the biggest 2,000)" if len(hits) > 2000 else ""))
        else:
            top = self.folder_item(res.folders[res.root], f"{os.path.basename(res.root) or res.root}  (everything)")
            self.tree.addTopLevelItem(top)
            self.fill_children(top, res.root)
            top.setExpanded(True)
            self.status.setText("Click a column header to sort, expand a folder to drill down, right-click for options.")
        self.tree.setSortingEnabled(True)

    # ---- batch selection ------------------------------------------------
    def batch_limit(self) -> int | None:
        v = BATCH_VALUES[self.batch_combo.currentIndex()]
        return self.custom_bytes if v == "custom" else v

    def on_batch_activated(self, idx: int) -> None:
        if BATCH_VALUES[idx] == "custom":
            gb, ok = QInputDialog.getDouble(self, "Custom batch size", "Batch size in GB:",
                                            float(self.custom_bytes / GIB), 1.0, 1_000_000.0, 0)
            if not ok:
                self.batch_combo.setCurrentIndex(self._last_batch)
                return
            self.custom_bytes = int(gb * GIB)
            self.batch_combo.setItemText(idx, f"Custom: {human_size(self.custom_bytes)}")
            self.settings.setValue("custom_bytes", self.custom_bytes)
        self._last_batch = idx
        self.settings.setValue("batch_idx", idx)
        self.update_batch()

    def covered(self, path: str) -> bool:
        """True if a checked folder above this path already includes it."""
        d = os.path.dirname(path)
        while len(d) >= len(self.result.root):
            if d in self._dirs:
                return True
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
        return False

    def apply_check(self, item: QTreeWidgetItem) -> None:
        flags = item.flags()
        if not item.data(0, ROLE_CONV):          # nothing to convert: no checkbox at all
            item.setData(COL_CHECK, Qt.CheckStateRole, None)
            item.setFlags(flags & ~Qt.ItemIsUserCheckable)
            return
        path = item.data(0, ROLE_PATH)
        covered = self.covered(path)
        on = covered or path in self.checked
        item.setFlags(flags & ~Qt.ItemIsUserCheckable if covered else flags | Qt.ItemIsUserCheckable)
        item.setCheckState(COL_CHECK, Qt.Checked if on else Qt.Unchecked)
        item.setData(COL_CHECK, Qt.UserRole, 1 if on else 0)

    def walk(self, item: QTreeWidgetItem):
        yield item
        for i in range(item.childCount()):
            yield from self.walk(item.child(i))

    def refresh_checks(self) -> None:
        self._refreshing = True
        self.tree.setUpdatesEnabled(False)
        for i in range(self.tree.topLevelItemCount()):
            for it in self.walk(self.tree.topLevelItem(i)):
                if it.data(0, ROLE_KIND) in ("dir", "file"):
                    self.apply_check(it)
        self.tree.setUpdatesEnabled(True)
        self._refreshing = False
        self.update_batch()

    def on_item_changed(self, item: QTreeWidgetItem, col: int) -> None:
        if col != COL_CHECK or self._refreshing or not self.result:
            return
        path, kind = item.data(0, ROLE_PATH), item.data(0, ROLE_KIND)
        if item.checkState(COL_CHECK) == Qt.Checked:
            if kind == "dir":                     # a folder swallows anything checked inside it
                pre = path + os.sep
                self.checked = {p: k for p, k in self.checked.items() if not p.startswith(pre)}
            self.checked[path] = kind
        else:
            self.checked.pop(path, None)
        self._dirs = {p for p, k in self.checked.items() if k == "dir"}
        self.refresh_checks()

    def selected_files(self) -> list[MediaFile]:
        """Every non-AV1 video covered by the checked folders and files (no double counting)."""
        if not self.result or not self.checked:
            return []
        files = {p for p, k in self.checked.items() if k == "file"}
        out = []
        for m in self.result.media:
            if m.codec in NON_CONVERTIBLE:
                continue
            if m.path in files or self.covered(m.path):
                out.append(m)
        return out

    def clear_checks(self) -> None:
        self.checked, self._dirs = {}, set()
        if self.result:
            self.refresh_checks()
        else:
            self.update_batch()

    def update_batch(self) -> None:
        files = self.selected_files()
        total = sum(m.size for m in files)
        self.add_btn.setEnabled(bool(files))
        nd = sum(1 for k in self.checked.values() if k == "dir")
        nf = len(self.checked) - nd
        parts = ([f"{nd:,} folder{'s' if nd != 1 else ''}"] if nd else []) + \
                ([f"{nf:,} file{'s' if nf != 1 else ''}"] if nf else [])
        self.selection.setText(f"<b>Checked:</b> {' + '.join(parts) or 'nothing'} &nbsp;→&nbsp; "
                               f"{len(files):,} videos, <b>{human_size(total)}</b> to convert")
        limit = self.batch_limit()
        over = limit is not None and total > limit
        if limit is not None:
            self.meter.setValue(int(min(total / limit, 1.0) * 1000))
            self.meter.setFormat(f"{human_size(total)} / {human_size(limit)}  ({100 * total / limit:.0f}%)")
            color = "#d64545" if over else "#d99a1e" if total >= 0.9 * limit else "#2e9e5b"
        else:
            self.meter.setValue(0)
            self.meter.setFormat(f"{human_size(total)} checked (no limit)")
            color = "#2e9e5b"
        self.meter.setStyleSheet(
            f"QProgressBar {{ border: 2px solid {'#d64545' if over else '#8a8a8a'}; border-radius: 4px; text-align: center; }}"
            f"QProgressBar::chunk {{ background: {color}; }}")
        self.warning.setText(f"⚠ Over batch size by {human_size(total - limit)}" if over else "")

    # ---- HandBrake queue ------------------------------------------------
    def queue(self) -> QueueWindow:
        if self.queue_win is None:
            self.queue_win = QueueWindow(self)
            self.queue_win.changed.connect(
                lambda: self.show_queue_btn.setText(f"Show queue ({self.queue_win.pending()})"))
        return self.queue_win

    def show_queue(self) -> None:
        q = self.queue()
        q.show()
        q.raise_()
        q.activateWindow()

    def add_to_queue(self) -> None:
        files = self.selected_files()
        if not files:
            return
        cli = find_cli()
        if not cli:
            QMessageBox.critical(self, "AV1 Scout", "HandBrakeCLI wasn't found on your PATH.\n\n"
                                 "Install it first (Fedora/Nobara: sudo dnf install HandBrake-cli).")
            return
        total, limit = sum(m.size for m in files), self.batch_limit()
        if limit is not None and total > limit:
            ask = QMessageBox.question(
                self, "Over batch size",
                f"Your checked files are {human_size(total - limit)} over the {human_size(limit)} batch size.\n\n"
                "Add them anyway?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ask != QMessageBox.Yes:
                return
        dlg = AddToQueueDialog(files, cli, self.settings, self)
        if not dlg.exec():
            return
        opts = dlg.options()
        taken = {m.path for m in files}            # an output may never land on a source file
        jobs = []
        for m in sorted(files, key=lambda m: m.path.lower()):
            dst = unique_output(output_path(m.path, self.result.root, opts.dest, opts.container, opts.keep), taken)
            jobs.append(Job(m.path, dst, m.size, opts.preset.name, opts.container, opts.preset.source))
        q = self.queue()
        q.cli = cli
        q.add_jobs(jobs)
        self.clear_checks()
        self.show_queue()

    def context_menu(self, pos) -> None:
        it = self.tree.itemAt(pos)
        if not it or it.data(0, ROLE_KIND) not in ("dir", "file"):
            return
        kind, path = it.data(0, ROLE_KIND), it.data(0, ROLE_PATH)
        menu = QMenu(self)
        a_open = menu.addAction("Open in file manager" if kind == "dir" else "Show containing folder")
        a_copy = menu.addAction("Copy path")
        act = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if act is a_open:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path if kind == "dir" else os.path.dirname(path)))
        elif act is a_copy:
            QGuiApplication.clipboard().setText(path)

    def closeEvent(self, event) -> None:
        if self.queue_win and self.queue_win.is_running():
            ask = QMessageBox.question(self, "Encoding in progress",
                                       "A HandBrake encode is still running. Quit and cancel it?",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ask != QMessageBox.Yes:
                event.ignore()
                return
        if self.queue_win:
            self.queue_win.shutdown()
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait()
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("AV1 Scout")
    app.setDesktopFileName("av1-scout")      # lets the desktop match the window to its menu entry and icon
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("assets") / "av1-scout.svg")))
    win = MainWindow(sys.argv[1] if len(sys.argv) > 1 else "")
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
