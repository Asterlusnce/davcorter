"""The queue / progress screen. Renders jobs cleanly in the landscape workspace."""

from dataclasses import dataclass

from gi.repository import Adw, Gtk

from ..core.jobs import (Job, QUEUED, RUNNING, DONE, FAILED, SKIPPED, CANCELLED,
                         TERMINAL)
from ..helpers import format_time
from .widgets import esc

STATUS_ICONS = {
    QUEUED: ("document-open-recent-symbolic", []),
    RUNNING: ("media-playback-start-symbolic", ["accent"]),
    DONE: ("emblem-ok-symbolic", ["success"]),
    FAILED: ("dialog-error-symbolic", ["error"]),
    SKIPPED: ("go-next-symbolic", ["dim-label"]),
    CANCELLED: ("process-stop-symbolic", ["warning"]),
}


@dataclass(eq=False)
class JobRowWidgets:
    row: object
    icon: object
    bar: object
    up: object
    down: object
    again: object
    cancel: object
    remove: object
    info: object


class QueuePage:
    def __init__(self, win):
        self.win = win
        self.rows: dict = {}
        self.widget = self._build()

    def _build(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=16, margin_bottom=16, margin_start=20, margin_end=20)

        # Top summary & controls card
        summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        summary_card.add_css_class("card")

        card_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                             margin_top=14, margin_bottom=14, margin_start=16, margin_end=16)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        titles_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                             hexpand=True, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(label="Render Queue", xalign=0)
        self.title.add_css_class("title-3")
        self.progress_status = Gtk.Label(label="Queue is empty", xalign=0, wrap=True)
        self.progress_status.add_css_class("dim-label")
        self.progress_status.add_css_class("caption")
        titles_box.append(self.title)
        titles_box.append(self.progress_status)
        top_bar.append(titles_box)

        self.progress_eta = Gtk.Label(label="", xalign=1, valign=Gtk.Align.CENTER)
        self.progress_eta.add_css_class("dim-label")
        self.progress_eta.add_css_class("caption")
        top_bar.append(self.progress_eta)

        btns = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.start_btn = Gtk.Button(label="Start Queue")
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.connect("clicked", lambda _b: self.win.start_queue())
        retry_btn = Gtk.Button(label="Retry Failed")
        retry_btn.connect("clicked", lambda _b: self.win.retry_failed())
        clear_btn = Gtk.Button(label="Clear Finished")
        clear_btn.connect("clicked", lambda _b: self.win.clear_finished())
        cancel_btn = Gtk.Button(label="Cancel All")
        cancel_btn.add_css_class("destructive-action")
        cancel_btn.connect("clicked", lambda _b: self.win.cancel_all())
        for b in (self.start_btn, retry_btn, clear_btn, cancel_btn):
            btns.append(b)
        top_bar.append(btns)
        card_inner.append(top_bar)

        self.progress_bar = Gtk.ProgressBar(show_text=True)
        card_inner.append(self.progress_bar)
        summary_card.append(card_inner)
        box.append(summary_card)

        # Job list (with clean empty placeholder)
        self.list_stack = Gtk.Stack(vexpand=True)
        empty_state = Adw.StatusPage(
            icon_name="view-list-symbolic",
            title="No Jobs in Queue",
            description="Select clips in the Convert tab and click Convert Now or Add to Queue.",
        )
        empty_btn = Gtk.Button(label="Go to Convert", halign=Gtk.Align.CENTER)
        empty_btn.add_css_class("pill")
        empty_btn.connect("clicked", lambda _b: self.win.show_page("settings"))
        empty_state.set_child(empty_btn)
        self.list_stack.add_named(empty_state, "empty")

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("boxed-list")
        sc = Gtk.ScrolledWindow(vexpand=True, min_content_height=220)
        sc.set_child(self.listbox)
        self.list_stack.add_named(sc, "list")
        self.list_stack.set_visible_child_name("empty")
        box.append(self.list_stack)

        # Collapsible FFmpeg console log
        expander = Gtk.Expander(label="FFmpeg Console Output")
        self.log_buffer = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR)
        for m in ("top", "bottom", "left", "right"):
            getattr(self.log_view, f"set_{m}_margin")(8)
        self.log_end_mark = self.log_buffer.create_mark(
            "end", self.log_buffer.get_end_iter(), False)
        log_sc = Gtk.ScrolledWindow(min_content_height=140)
        log_sc.add_css_class("card")
        log_sc.set_child(self.log_view)
        expander.set_child(log_sc)
        box.append(expander)
        return box

    # ---------- log ----------

    def append_log(self, text: str) -> None:
        self.log_buffer.insert(self.log_buffer.get_end_iter(), text + "\n")
        self.log_view.scroll_to_mark(self.log_end_mark, 0.0, False, 0.0, 0.0)

    # ---------- rows ----------

    def add_job(self, job: Job) -> None:
        row = Adw.ActionRow()
        icon = Gtk.Image()
        row.add_prefix(icon)
        bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER)
        bar.set_size_request(120, -1)

        def btn(icon_name, tip, cb):
            b = Gtk.Button(icon_name=icon_name, valign=Gtk.Align.CENTER)
            b.add_css_class("flat")
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda _b: cb(job))
            return b

        w = JobRowWidgets(
            row=row, icon=icon, bar=bar,
            up=btn("go-up-symbolic", "Move up", lambda j: self.win.move_job(j, -1)),
            down=btn("go-down-symbolic", "Move down", lambda j: self.win.move_job(j, +1)),
            again=btn("view-refresh-symbolic", "Retry / run again", self.win.run_again),
            cancel=btn("process-stop-symbolic", "Cancel this file", self.win.cancel_job),
            remove=btn("user-trash-symbolic", "Remove from queue", self.win.remove_job),
            info=btn("dialog-information-symbolic", "Details & ffmpeg command",
                     self.win.show_job_details),
        )
        row.add_suffix(bar)
        for b in (w.up, w.down, w.again, w.cancel, w.info, w.remove):
            row.add_suffix(b)
        self.rows[job] = w
        self.listbox.append(row)
        self.update_job(job)

    def update_job(self, job: Job) -> None:
        w = self.rows.get(job)
        if not w:
            return
        icon_name, css = STATUS_ICONS[job.status]
        w.icon.set_from_icon_name(icon_name)
        w.icon.set_css_classes(css)
        w.row.set_title(esc(job.input_path.rsplit("/", 1)[-1]))
        status = {QUEUED: "Queued", RUNNING: f"{int(job.progress * 100)}%"}.get(job.status, "")
        if job.message:
            status = f"{status} · {job.message}" if status else job.message
        w.row.set_subtitle(esc(f"→ {job.output_path}\n{status}"))
        w.bar.set_visible(job.status == RUNNING)
        w.bar.set_fraction(job.progress)
        w.up.set_visible(job.status == QUEUED)
        w.down.set_visible(job.status == QUEUED)
        w.cancel.set_visible(job.status == RUNNING)
        w.remove.set_visible(job.status != RUNNING)
        w.again.set_visible(job.status in TERMINAL)

    def rebuild_order(self, jobs: list) -> None:
        for w in self.rows.values():
            if w.row.get_parent() is not None:
                self.listbox.remove(w.row)
        for j in jobs:
            if j in self.rows:
                self.listbox.append(self.rows[j].row)

    def remove_job(self, job: Job) -> None:
        w = self.rows.pop(job, None)
        if w is not None:
            self.listbox.remove(w.row)

    # ---------- overall progress ----------

    def update_overall(self, jobs: list, active_workers: int, batch_started,
                       batch_initial_done: int = 0) -> None:
        n = len(jobs)
        self.list_stack.set_visible_child_name("list" if n else "empty")
        self.title.set_label(f"Render Queue ({n})" if n else "Render Queue")
        if not n:
            self.progress_bar.set_fraction(0)
            self.progress_bar.set_text("0 / 0")
            self.progress_status.set_label("No active conversions")
            self.progress_eta.set_label("")
            self.start_btn.set_sensitive(False)
            return
        total_prog = sum(1.0 if j.status in TERMINAL else (j.progress if j.status == RUNNING else 0.0)
                         for j in jobs)
        frac = total_prog / n
        done = sum(1 for j in jobs if j.status in TERMINAL)
        self.progress_bar.set_fraction(frac)
        self.progress_bar.set_text(f"{done} / {n} completed")
        running = [j for j in jobs if j.status == RUNNING]
        if running:
            self.progress_status.set_label("Encoding: " + ", ".join(
                f"{j.input_path.rsplit('/', 1)[-1]} ({int(j.progress * 100)}%)"
                for j in running))
        else:
            queued = sum(1 for j in jobs if j.status == QUEUED)
            self.progress_status.set_label(f"Paused — {queued} waiting" if queued else "All jobs finished")
        batch_n = max(1, n - batch_initial_done)
        batch_frac = max(0.0, min(1.0, (total_prog - batch_initial_done) / batch_n))
        if running and batch_started and batch_frac > 0.02:
            import time
            elapsed = time.monotonic() - batch_started
            self.progress_eta.set_label(
                f"ETA {format_time(elapsed * (1 - batch_frac) / batch_frac)}")
        else:
            self.progress_eta.set_label("")
        self.start_btn.set_sensitive(active_workers == 0 and any(j.status == QUEUED for j in jobs))
