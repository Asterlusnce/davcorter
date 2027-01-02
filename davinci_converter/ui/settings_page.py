"""Main workspace screen: two-column landscape layout with an embedded
in-app media player + media pool on the left, and a focused conversion
inspector + pinned action bar on the right."""

import os
from dataclasses import replace

from gi.repository import Adw, Gdk, Gtk, Pango

from ..options import (VIDEO_MODES, RESOLUTIONS, QUALITIES, AUDIO_CODECS,
                         SAMPLE_RATES, OUTPUT_TYPES, FILENAME_MODES,
                         EXISTS_OPTIONS, PARALLEL_JOB_OPTIONS, VIDEO_EXTS,
                         AUDIO_EXTS, LARGE_ESTIMATE_GB)
from ..core.codecs import VIDEO_CODECS, codec_info
from ..core.estimate import change_text, estimate_total
from ..core.media import MediaInfo, describe_media, resolve_compatibility
from ..core.presets import PRESET_NAMES, PRESET_BY_NAME, COMPARE_PRESETS
from ..core.settings import ConversionSettings
from ..helpers import format_size, format_time, get_file_size_mb
from .widgets import esc, make_combo_row, combo_value, set_combo_value


def parallel_label(n: int) -> str:
    return PARALLEL_JOB_OPTIONS[min(max(n, 1), len(PARALLEL_JOB_OPTIONS)) - 1]


# ---- pure text builders (no widgets touched) ----

def estimate_summary(est, n_files: int, pending: bool) -> tuple:
    """Return (headline, subtitle, full_tooltip) for the pinned conversion footer."""
    if not n_files:
        return ("No clips selected", "Add video or audio files on the left to begin", "")
    if est is None:
        msg = "Analyzing media…" if pending else "Duration unavailable for size estimate"
        return (f"{n_files} clip(s) ready", msg, msg)

    change = change_text(est)
    headline = f"Est. ~{format_size(est.est_mb)}"
    if change:
        headline += f"  ({change})"

    rate_bits = []
    if est.video_mbps:
        rate_bits.append(f"~{est.video_mbps:.0f} Mb/s video")
    if est.audio_mbps:
        rate_bits.append(f"~{est.audio_mbps:.1f} Mb/s audio")
    rate_str = " + ".join(rate_bits)

    sub_parts = [f"Range {format_size(est.low_mb)}–{format_size(est.high_mb)}"]
    if rate_str:
        sub_parts.append(rate_str)
    if pending or est.counted < n_files:
        sub_parts.append("partial")
    subtitle = " · ".join(sub_parts)

    full = [
        f"Source: {format_size(est.source_mb)} across {est.counted} clip(s) ({format_time(est.duration)})",
        f"Estimated output: ~{format_size(est.est_mb)} (likely {format_size(est.low_mb)}–{format_size(est.high_mb)})",
    ]
    if rate_str:
        full.append(f"Average bitrate: {rate_str}")
    full.append("Rough estimate — actual output size depends on scene complexity.")
    return (headline, subtitle, "\n".join(full))


def estimate_text(est, n_files: int, pending: bool) -> str:
    """Kept for compatibility; returns multi-line estimate text."""
    headline, subtitle, full = estimate_summary(est, n_files, pending)
    return full or f"{headline} — {subtitle}"


def compare_rows(s: ConversionSettings, infos: list, n_files: int) -> list:
    """(title, subtitle) for each workflow preset, sized against the current files."""
    rows = []
    for p in COMPARE_PRESETS:
        s2 = replace(s, preset=p.name, **p.overrides)
        est = estimate_total(infos, s2, n_files)
        if est is None:
            continue
        big = est.est_mb > LARGE_ESTIMATE_GB * 1024
        rows.append((p.name,
                     f"~{format_size(est.est_mb)} "
                     f"({format_size(est.low_mb)}–{format_size(est.high_mb)}) · "
                     f"{change_text(est)}" + (" ⚠" if big else "")))
    return rows


def files_summary(files: list, media_info: dict) -> str:
    if not files:
        return "0 clips"
    total_mb = sum(get_file_size_mb(p) for p in files)
    dur = sum(media_info[p].duration for p in files if p in media_info)
    noun = "clip" if len(files) == 1 else "clips"
    parts = [f"{len(files)} {noun}", format_size(total_mb)]
    if dur:
        parts.append(format_time(dur))
    return " · ".join(parts)


class SettingsPage:
    def __init__(self, win):
        self.win = win
        self._applying = False
        self._selecting_row = False
        self._file_rows: dict = {}          # path -> dict of row widgets
        self._compare_children: list = []
        self._chooser = None                # keep FileChooserNative alive
        self._preview_path = None
        self._media_file = None             # active Gtk.MediaFile
        self._media_signals: list = []
        self.widget = self._build()

    # ================= build =================

    def _build(self):
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL,
                          wide_handle=True,
                          shrink_start_child=False,
                          shrink_end_child=False,
                          resize_start_child=True,
                          resize_end_child=True)
        paned.set_position(640)

        paned.set_start_child(self._build_left_media_pane())
        paned.set_end_child(self._build_right_inspector_pane())
        return paned

    def _build_left_media_pane(self) -> Gtk.Widget:
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=14, margin_bottom=14, margin_start=14, margin_end=10)
        left.set_size_request(460, -1)

        # ---- Top: In-App Source Monitor ----
        monitor_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        monitor_card.add_css_class("card")
        monitor_card.set_overflow(Gtk.Overflow.HIDDEN)

        # Video / audio stage
        self.player_stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            transition_duration=120,
            hexpand=True,
            vexpand=True,
        )
        self.player_stack.set_size_request(-1, 270)
        self.player_stack.add_css_class("monitor-stage")

        # 1) Empty state (no files loaded)
        empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                            halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                            margin_top=24, margin_bottom=24, margin_start=24, margin_end=24)
        empty_icon = Gtk.Image(icon_name="video-x-generic-symbolic", pixel_size=48)
        empty_icon.add_css_class("dim-label")
        empty_title = Gtk.Label(label="Drop Media Here")
        empty_title.add_css_class("title-3")
        empty_sub = Gtk.Label(
            label="Preview clips directly in-app and convert them for DaVinci Resolve",
            wrap=True, justify=Gtk.Justification.CENTER,
        )
        empty_sub.add_css_class("dim-label")
        empty_sub.add_css_class("caption")
        empty_pick_btn = Gtk.Button(label="Select Files…", halign=Gtk.Align.CENTER, margin_top=6)
        empty_pick_btn.add_css_class("suggested-action")
        empty_pick_btn.add_css_class("pill")
        empty_pick_btn.connect("clicked", self._on_pick_files)
        for w in (empty_icon, empty_title, empty_sub, empty_pick_btn):
            empty_box.append(w)
        self.player_stack.add_named(empty_box, "empty")

        # 2) Live in-app video stage (Gtk.Picture bound to Gtk.MediaFile paintable)
        video_overlay = Gtk.Overlay(hexpand=True, vexpand=True)
        self.video_pic = Gtk.Picture(
            content_fit=Gtk.ContentFit.CONTAIN,
            can_shrink=True,
            hexpand=True,
            vexpand=True,
        )
        video_overlay.set_child(self.video_pic)

        self.play_badge = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.play_badge.add_css_class("play-pill")
        self.play_badge.set_can_target(False)
        play_icon = Gtk.Image(icon_name="media-playback-start-symbolic", pixel_size=28)
        self.play_badge.append(play_icon)
        video_overlay.add_overlay(self.play_badge)

        click = Gtk.GestureClick.new()
        click.connect("released", lambda *_a: self.toggle_playback())
        video_overlay.add_controller(click)
        self.player_stack.add_named(video_overlay, "video")

        # 3) Audio-only stage
        audio_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                            halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        audio_icon = Gtk.Image(icon_name="audio-x-generic-symbolic", pixel_size=48)
        audio_icon.add_css_class("accent")
        self.audio_stage_label = Gtk.Label(label="Audio Clip")
        self.audio_stage_label.add_css_class("title-4")
        audio_hint = Gtk.Label(label="Use the playback bar below to listen")
        audio_hint.add_css_class("dim-label")
        audio_hint.add_css_class("caption")
        for w in (audio_icon, self.audio_stage_label, audio_hint):
            audio_box.append(w)
        self.player_stack.add_named(audio_box, "audio")

        # 4) Static frame fallback (if GStreamer lacks a codec on non-Nix distros)
        fallback_overlay = Gtk.Overlay(hexpand=True, vexpand=True)
        self.fallback_pic = Gtk.Picture(
            content_fit=Gtk.ContentFit.CONTAIN,
            can_shrink=True,
            hexpand=True,
            vexpand=True,
        )
        fallback_overlay.set_child(self.fallback_pic)
        self.fallback_note = Gtk.Label(
            label="Frame preview (install GStreamer libav/good plugins for live playback)",
            halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
            margin_bottom=10,
        )
        self.fallback_note.add_css_class("osd")
        self.fallback_note.add_css_class("caption")
        self.fallback_note.add_css_class("fallback-pill")
        fallback_overlay.add_overlay(self.fallback_note)
        self.player_stack.add_named(fallback_overlay, "fallback")

        self.player_stack.set_visible_child_name("empty")
        monitor_card.append(self.player_stack)

        # Native timeline scrubber + play/pause + time + volume bar
        self.media_controls = Gtk.MediaControls()
        self.media_controls.add_css_class("monitor-controls")
        self.media_controls.set_visible(False)
        monitor_card.append(self.media_controls)

        # Clip metadata & Resolve compatibility bar
        self.clip_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10,
                                margin_top=8, margin_bottom=10, margin_start=12, margin_end=12)
        self.clip_bar.set_visible(False)
        clip_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self.preview_title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.preview_title.add_css_class("heading")
        self.preview_meta = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.preview_meta.add_css_class("dim-label")
        self.preview_meta.add_css_class("caption")
        clip_text_box.append(self.preview_title)
        clip_text_box.append(self.preview_meta)
        self.clip_bar.append(clip_text_box)

        self.resolve_badge = Gtk.Label(valign=Gtk.Align.CENTER)
        self.resolve_badge.add_css_class("caption")
        self.resolve_badge.add_css_class("resolve-badge")
        self.resolve_badge.set_visible(False)
        self.clip_bar.append(self.resolve_badge)
        monitor_card.append(self.clip_bar)

        left.append(monitor_card)

        # ---- Bottom: Media Pool (Source Clips) ----
        pool_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pool_titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True,
                              valign=Gtk.Align.CENTER)
        pool_heading = Gtk.Label(label="Source Clips", xalign=0)
        pool_heading.add_css_class("heading")
        self.pool_summary_label = Gtk.Label(label="No clips added — drag & drop files anywhere",
                                            xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.pool_summary_label.add_css_class("dim-label")
        self.pool_summary_label.add_css_class("caption")
        pool_titles.append(pool_heading)
        pool_titles.append(self.pool_summary_label)
        pool_header.append(pool_titles)

        add_files_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        add_content = Adw.ButtonContent(icon_name="list-add-symbolic", label="Add Files…")
        add_files_btn.set_child(add_content)
        add_files_btn.connect("clicked", self._on_pick_files)

        self.clear_btn = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
        self.clear_btn.set_sensitive(False)
        self.clear_btn.connect("clicked", lambda _b: self.win.clear_files())
        pool_header.append(add_files_btn)
        pool_header.append(self.clear_btn)
        left.append(pool_header)

        pool_scroller = Gtk.ScrolledWindow(vexpand=True, min_content_height=165)
        pool_scroller.add_css_class("card")
        self.files_stack = Gtk.Stack()

        pool_empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                             halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                             margin_top=20, margin_bottom=20)
        pool_empty_lbl = Gtk.Label(label="Your clip list is empty")
        pool_empty_lbl.add_css_class("dim-label")
        pool_empty_sub = Gtk.Label(label="H.264 / H.265 / MKV / MOV / MP4 / audio files supported")
        pool_empty_sub.add_css_class("dim-label")
        pool_empty_sub.add_css_class("caption")
        pool_empty.append(pool_empty_lbl)
        pool_empty.append(pool_empty_sub)
        self.files_stack.add_named(pool_empty, "empty")

        self.files_listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.files_listbox.add_css_class("navigation-sidebar")
        self.files_listbox.connect("row-selected", self._on_listbox_row_selected)
        self.files_stack.add_named(self.files_listbox, "list")
        self.files_stack.set_visible_child_name("empty")

        pool_scroller.set_child(self.files_stack)
        left.append(pool_scroller)
        return left

    def _build_right_inspector_pane(self) -> Gtk.Widget:
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.set_size_request(430, -1)

        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        inspector = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                            margin_top=14, margin_bottom=16, margin_start=10, margin_end=14)
        scroller.set_child(inspector)

        # ---- Group 1: Preset & Destination ----
        preset_group = Adw.PreferencesGroup(title="Preset &amp; Destination")
        inspector.append(preset_group)

        self.preset_row = make_combo_row("Workflow Preset", PRESET_NAMES)
        self.preset_row.connect("notify::selected", self._on_preset_changed)
        preset_group.add(self.preset_row)

        self.output_type_row = make_combo_row("Output Type", OUTPUT_TYPES)
        self.output_type_row.connect("notify::selected", self._on_field_changed)
        preset_group.add(self.output_type_row)

        self.folder_row = Adw.ActionRow(title="Output Folder", subtitle=esc(self.win.output_folder))
        open_folder_btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        open_folder_btn.add_css_class("flat")
        open_folder_btn.set_tooltip_text("Open output folder")
        open_folder_btn.connect("clicked", lambda _b: self.win.open_path(self.win.output_folder))
        folder_btn = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        folder_btn.connect("clicked", self._on_pick_folder)
        self.folder_row.add_suffix(open_folder_btn)
        self.folder_row.add_suffix(folder_btn)
        preset_group.add(self.folder_row)

        # ---- Group 2: Video & Audio Format ----
        format_group = Adw.PreferencesGroup(title="Format")
        inspector.append(format_group)

        self.video_codec_row = make_combo_row("Video Codec", VIDEO_CODECS)
        self.resolution_row = make_combo_row(
            "Resolution", RESOLUTIONS,
            subtitle="Short-side target; smaller sources are never upscaled")
        self.quality_row = make_combo_row(
            "Quality", QUALITIES,
            subtitle="Controls H.264 / H.265 / MJPEG and compressed audio")
        for r in (self.video_codec_row, self.resolution_row, self.quality_row):
            r.connect("notify::selected", self._on_field_changed)
            format_group.add(r)

        self.convert_audio_row = Adw.SwitchRow(
            title="Convert Audio", active=True,
            subtitle="Off copies original audio untouched")
        self.convert_audio_row.connect("notify::active", self._on_field_changed)
        self.audio_codec_row = make_combo_row("Audio Codec", AUDIO_CODECS)
        self.audio_codec_row.connect("notify::selected", self._on_field_changed)
        self.sample_rate_row = make_combo_row("Sample Rate", SAMPLE_RATES)
        self.sample_rate_row.connect("notify::selected", self._on_field_changed)
        for r in (self.convert_audio_row, self.audio_codec_row, self.sample_rate_row):
            format_group.add(r)

        # ---- Group 3: Collapsible Fine-Tuning & Advanced ----
        more_group = Adw.PreferencesGroup(title="More Options")
        inspector.append(more_group)

        # 3a) File naming, overwrite policy & stream copy
        self.naming_expander = Adw.ExpanderRow(title="File Naming &amp; Stream Copy")
        self.video_mode_row = make_combo_row(
            "Video Mode", VIDEO_MODES,
            subtitle="Use 'Copy' to remux/fix audio without re-encoding video")
        self.video_mode_row.connect("notify::selected", self._on_field_changed)
        self.filename_mode_row = make_combo_row("Filename Pattern", FILENAME_MODES)
        self.filename_mode_row.connect("notify::selected", self._on_other_changed)
        self.custom_suffix_row = Adw.EntryRow(title="Custom Suffix", text="_custom")
        self.custom_suffix_row.set_visible(False)
        self.custom_suffix_row.connect("changed", self._on_other_changed)
        self.on_exists_row = make_combo_row("If Output Exists", EXISTS_OPTIONS)
        self.on_exists_row.connect("notify::selected", self._on_other_changed)
        for r in (self.video_mode_row, self.filename_mode_row,
                  self.custom_suffix_row, self.on_exists_row):
            self.naming_expander.add_row(r)
        more_group.add(self.naming_expander)

        # 3b) GPU & parallel jobs
        self.hw_expander = Adw.ExpanderRow(title="Hardware &amp; Performance")
        self.use_gpu_row = Adw.SwitchRow(
            title="GPU Encode (NVENC)", subtitle="Hardware H.264 / H.265 encoding",
            active=self.win.has_nvenc)
        self.use_gpu_row.set_sensitive(self.win.has_nvenc)
        self.use_gpu_row.connect("notify::active", self._on_other_changed)
        self.hwaccel_decode_row = Adw.SwitchRow(
            title="GPU Decode (NVDEC)", active=self.win.has_nvdec,
            subtitle="Decode source on GPU (falls back to CPU automatically)")
        self.hwaccel_decode_row.set_sensitive(self.win.has_nvdec)
        self.hwaccel_decode_row.connect("notify::active", self._on_other_changed)
        self.parallel_row = make_combo_row(
            "Parallel Jobs", PARALLEL_JOB_OPTIONS,
            subtitle="Concurrent FFmpeg processes")
        self.parallel_row.connect("notify::selected", self._on_other_changed)
        for r in (self.use_gpu_row, self.hwaccel_decode_row, self.parallel_row):
            self.hw_expander.add_row(r)
        more_group.add(self.hw_expander)
        self.set_hw_availability(self.win.has_nvenc, self.win.has_nvdec)

        # 3c) Compare presets size table
        self.compare_row = Adw.ExpanderRow(
            title="Compare Preset Sizes",
            subtitle="Estimated output size for every workflow preset")
        more_group.add(self.compare_row)

        # 3d) FFmpeg command, dry run & custom path
        self.adv_expander = Adw.ExpanderRow(
            title="FFmpeg Command &amp; Dry Run",
            subtitle="Inspect generated CLI command or set custom FFmpeg path")
        self.dry_run_row = Adw.SwitchRow(
            title="Dry Run Only",
            subtitle="Save conversion plan to a text file without encoding",
            active=False)
        self.dry_run_row.connect("notify::active", self._on_other_changed)
        self.ffmpeg_path_row = Adw.EntryRow(
            title="Custom FFmpeg Folder (blank = system PATH)",
            show_apply_button=True,
            text=self.win.config.get("ffmpeg_path", ""))
        self.ffmpeg_path_row.connect(
            "apply", lambda r: self.win.apply_ffmpeg_path(r.get_text().strip()))

        cmd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                          margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        cmd_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        cmd_title = Gtk.Label(label="Command preview (first clip)", xalign=0, hexpand=True)
        cmd_title.add_css_class("caption")
        cmd_title.add_css_class("dim-label")
        copy_cmd_btn = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
        copy_cmd_btn.add_css_class("flat")
        copy_cmd_btn.set_tooltip_text("Copy FFmpeg command")
        copy_cmd_btn.connect("clicked", self._on_copy_command)
        cmd_hdr.append(cmd_title)
        cmd_hdr.append(copy_cmd_btn)
        self.cmd_label = Gtk.Label(xalign=0, wrap=True, selectable=True,
                                   wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.cmd_label.add_css_class("monospace")
        self.cmd_label.add_css_class("caption")
        cmd_box.append(cmd_hdr)
        cmd_box.append(self.cmd_label)
        cmd_holder = Adw.PreferencesRow(activatable=False)
        cmd_holder.set_child(cmd_box)

        for r in (self.dry_run_row, self.ffmpeg_path_row, cmd_holder):
            self.adv_expander.add_row(r)
        more_group.add(self.adv_expander)

        # Subtle reset row
        reset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.END)
        reset_btn = Gtk.Button(label="Reset to Defaults")
        reset_btn.add_css_class("flat")
        reset_btn.connect("clicked", self._on_reset)
        reset_box.append(reset_btn)
        inspector.append(reset_box)

        right.append(scroller)

        # ---- Pinned Bottom Conversion Footer ----
        right.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                         margin_top=10, margin_bottom=12, margin_start=14, margin_end=14)
        footer.add_css_class("inspector-footer")

        # Warning banner (shown only when validation raises warnings)
        self.warning_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.warning_box.add_css_class("warning-box")
        self.warning_box.set_visible(False)
        warn_icon = Gtk.Image(icon_name="dialog-warning-symbolic", valign=Gtk.Align.START)
        warn_icon.add_css_class("warning")
        self.warning_label = Gtk.Label(xalign=0, wrap=True, hexpand=True,
                                       wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.warning_label.add_css_class("caption")
        self.warning_box.append(warn_icon)
        self.warning_box.append(self.warning_label)
        footer.append(self.warning_box)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        est_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                          hexpand=True, valign=Gtk.Align.CENTER)
        self.estimate_headline = Gtk.Label(label="No clips selected", xalign=0,
                                           ellipsize=Pango.EllipsizeMode.END)
        self.estimate_headline.add_css_class("heading")
        self.estimate_sub = Gtk.Label(label="Add files on the left to begin", xalign=0,
                                      ellipsize=Pango.EllipsizeMode.END)
        self.estimate_sub.add_css_class("dim-label")
        self.estimate_sub.add_css_class("caption")
        est_box.append(self.estimate_headline)
        est_box.append(self.estimate_sub)
        self._est_box = est_box
        action_bar.append(est_box)

        self.add_queue_btn = Gtk.Button(label="Add to Queue", valign=Gtk.Align.CENTER)
        self.add_queue_btn.set_sensitive(False)
        self.add_queue_btn.connect("clicked", lambda _b: self.win.request_enqueue(start=False))

        self.convert_btn = Gtk.Button(label="Convert Now", valign=Gtk.Align.CENTER)
        self.convert_btn.add_css_class("suggested-action")
        self.convert_btn.add_css_class("pill")
        self.convert_btn.set_sensitive(False)
        self.convert_btn.connect("clicked", lambda _b: self.win.request_enqueue(start=True))

        action_bar.append(self.add_queue_btn)
        action_bar.append(self.convert_btn)
        footer.append(action_bar)

        right.append(footer)
        return right

    # ================= in-app media playback =================

    def _release_media(self) -> None:
        if self._media_file is not None:
            for sid in self._media_signals:
                try:
                    self._media_file.disconnect(sid)
                except Exception:
                    pass
            self._media_signals = []
            try:
                self._media_file.set_playing(False)
                self._media_file.clear()
            except Exception:
                pass
            self._media_file = None
        self.media_controls.set_media_stream(None)
        self.video_pic.set_paintable(None)

    def pause_playback(self) -> None:
        if self._media_file is not None and self._media_file.get_playing():
            self._media_file.set_playing(False)

    def toggle_playback(self) -> None:
        if self._media_file is None:
            return
        if self._media_file.get_ended():
            self._media_file.seek(0)
            self._media_file.set_playing(True)
        else:
            self._media_file.set_playing(not self._media_file.get_playing())

    def _load_media_stream(self, path: str, info) -> None:
        self._release_media()
        if not path or not os.path.isfile(path):
            self.player_stack.set_visible_child_name("empty")
            self.media_controls.set_visible(False)
            return

        mf = Gtk.MediaFile.new_for_filename(path)
        self._media_file = mf
        self._media_signals = [
            mf.connect("notify::playing", self._on_media_playing_changed),
            mf.connect("notify::error", self._on_media_error),
            mf.connect("notify::prepared", self._on_media_prepared),
        ]
        self.video_pic.set_paintable(mf)
        self.media_controls.set_media_stream(mf)
        self.media_controls.set_visible(True)
        self.play_badge.set_visible(True)

        is_audio_only = info is not None and info.ok and info.width == 0
        if is_audio_only:
            self.audio_stage_label.set_label(os.path.basename(path))
            self.player_stack.set_visible_child_name("audio")
        else:
            self.player_stack.set_visible_child_name("video")

    def _on_media_playing_changed(self, mf, _pspec) -> None:
        self.play_badge.set_visible(not mf.get_playing())

    def _on_media_prepared(self, mf, _pspec) -> None:
        if mf.get_error() is not None:
            return
        if mf.is_prepared() and not mf.has_video() and mf.has_audio():
            if self._preview_path:
                self.audio_stage_label.set_label(os.path.basename(self._preview_path))
            self.player_stack.set_visible_child_name("audio")

    def _on_media_error(self, mf, _pspec) -> None:
        if mf.get_error() is None:
            return
        self.media_controls.set_visible(False)
        self.player_stack.set_visible_child_name("fallback")

    # ================= reading / writing settings =================

    def default_settings(self) -> ConversionSettings:
        return ConversionSettings(use_gpu=self.win.has_nvenc,
                                  use_hwaccel_decode=self.win.has_nvdec)

    def gather(self) -> ConversionSettings:
        parallel_str = combo_value(self.parallel_row)
        return ConversionSettings(
            preset=combo_value(self.preset_row) or "Custom",
            video_mode=combo_value(self.video_mode_row),
            resolution=combo_value(self.resolution_row),
            video_codec=combo_value(self.video_codec_row),
            quality=combo_value(self.quality_row),
            convert_audio=self.convert_audio_row.get_active(),
            audio_codec=combo_value(self.audio_codec_row),
            sample_rate=combo_value(self.sample_rate_row),
            output_type=combo_value(self.output_type_row),
            filename_mode=combo_value(self.filename_mode_row),
            custom_suffix=self.custom_suffix_row.get_text(),
            on_exists=combo_value(self.on_exists_row),
            use_gpu=self.use_gpu_row.get_active(),
            use_hwaccel_decode=self.hwaccel_decode_row.get_active(),
            dry_run=self.dry_run_row.get_active(),
            parallel_jobs=int(parallel_str.split(" ")[0]) if parallel_str else 1,
        )

    def apply(self, s: ConversionSettings) -> None:
        """Push settings into the widgets. Used by restore, reset and presets."""
        self._applying = True
        try:
            set_combo_value(self.preset_row, s.preset)
            set_combo_value(self.video_mode_row, s.video_mode)
            set_combo_value(self.resolution_row, s.resolution)
            set_combo_value(self.video_codec_row, s.video_codec)
            set_combo_value(self.quality_row, s.quality)
            self.convert_audio_row.set_active(s.convert_audio)
            set_combo_value(self.audio_codec_row, s.audio_codec)
            set_combo_value(self.sample_rate_row, s.sample_rate)
            set_combo_value(self.output_type_row, s.output_type)
            set_combo_value(self.filename_mode_row, s.filename_mode)
            self.custom_suffix_row.set_text(s.custom_suffix)
            set_combo_value(self.on_exists_row, s.on_exists)
            self.use_gpu_row.set_active(s.use_gpu and self.win.has_nvenc)
            self.hwaccel_decode_row.set_active(s.use_hwaccel_decode and self.win.has_nvdec)
            self.dry_run_row.set_active(s.dry_run)
            set_combo_value(self.parallel_row, parallel_label(s.parallel_jobs))
        finally:
            self._applying = False
        self.win.refresh_derived()

    def set_folder_label(self, folder: str) -> None:
        self.folder_row.set_subtitle(esc(folder))

    def set_gpu_switch(self, active: bool) -> None:
        self.use_gpu_row.set_active(active)

    def set_hwaccel_decode_switch(self, active: bool) -> None:
        self.hwaccel_decode_row.set_active(active)

    # ================= handlers =================

    def _on_preset_changed(self, row, _pspec):
        if self._applying:
            return
        preset = PRESET_BY_NAME.get(combo_value(row))
        if preset and preset.overrides:
            self.apply(replace(self.gather(), preset=preset.name, **preset.overrides))
        else:
            self.win.refresh_derived()

    def _on_field_changed(self, *_args):
        if self._applying or not self.win.ready:
            return
        if combo_value(self.preset_row) != "Custom":
            self._applying = True
            set_combo_value(self.preset_row, "Custom")
            self._applying = False
        self.win.refresh_derived()

    def _on_other_changed(self, *_args):
        if not self._applying and self.win.ready:
            self.win.refresh_derived()

    def _on_reset(self, _btn):
        self.apply(self.default_settings())
        self.win.show_toast("Settings reset to defaults")

    def _on_copy_command(self, _btn):
        text = self.cmd_label.get_label()
        if not text:
            return
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
            self.win.show_toast("FFmpeg command copied")

    def _on_listbox_row_selected(self, _listbox, row):
        if self._selecting_row or row is None:
            return
        path = getattr(row, "_media_path", None)
        if path:
            self.win.select_preview(path)

    def _on_pick_files(self, _btn=None):
        dialog = Gtk.FileChooserNative.new(
            "Select Media Files", self.win, Gtk.FileChooserAction.OPEN, "Select", "Cancel")
        dialog.set_select_multiple(True)
        for name, exts in (("Video Files", VIDEO_EXTS), ("Audio Files", AUDIO_EXTS)):
            flt = Gtk.FileFilter(name=name)
            for ext in exts:
                flt.add_pattern(f"*.{ext}")
                flt.add_pattern(f"*.{ext.upper()}")
            dialog.add_filter(flt)
        all_filter = Gtk.FileFilter(name="All Files")
        all_filter.add_pattern("*")
        dialog.add_filter(all_filter)

        def on_response(d, response):
            if response == Gtk.ResponseType.ACCEPT:
                model = d.get_files()
                paths = []
                for i in range(model.get_n_items()):
                    item = model.get_item(i)
                    if item and item.get_path():
                        paths.append(item.get_path())
                self.win.add_input_files(paths)
            self._chooser = None
        dialog.connect("response", on_response)
        self._chooser = dialog
        dialog.show()

    def _on_pick_folder(self, _btn):
        dialog = Gtk.FileChooserNative.new(
            "Select Output Folder", self.win, Gtk.FileChooserAction.SELECT_FOLDER,
            "Select", "Cancel")

        def on_response(d, response):
            if response == Gtk.ResponseType.ACCEPT:
                f = d.get_file()
                folder = f.get_path() if f else None
                if folder:
                    self.win.set_output_folder(folder)
            self._chooser = None
        dialog.connect("response", on_response)
        self._chooser = dialog
        dialog.show()

    # ================= display updates (called by the window) =================

    def set_hw_availability(self, has_nvenc: bool, has_nvdec: bool) -> None:
        self.use_gpu_row.set_sensitive(has_nvenc)
        self.hwaccel_decode_row.set_sensitive(has_nvdec)
        self.hwaccel_decode_row.set_subtitle(
            "Decode source on GPU (falls back to CPU automatically)" if has_nvdec
            else "Unavailable — no CUDA/NVDEC GPU detected"
        )

    def update_controls(self, s: ConversionSettings, has_nvenc: bool, has_nvdec: bool) -> None:
        """Enable/disable rows and keep expander summaries concise and informative."""
        ci = codec_info(s.video_codec)
        is_copy = s.video_mode.startswith("Copy")
        audio_only = s.output_type == "Audio only"
        video_only = s.output_type == "Video only"
        video_active = not audio_only and not is_copy

        self.video_mode_row.set_sensitive(not audio_only)
        self.resolution_row.set_sensitive(video_active)
        self.video_codec_row.set_sensitive(video_active)
        self.convert_audio_row.set_sensitive(not video_only and not audio_only)
        audio_on = not video_only and (s.convert_audio or audio_only)
        self.audio_codec_row.set_sensitive(audio_on)
        self.sample_rate_row.set_sensitive(audio_on)

        compressed_audio = audio_on and s.audio_codec in ("AAC", "MP3")
        quality_applies = (video_active and not ci.intra) or compressed_audio
        self.quality_row.set_sensitive(quality_applies)
        self.quality_row.set_subtitle(
            "Controls compression vs. file size" if quality_applies
            else "Fixed automatically by DNxHR / ProRes profile"
        )

        gpu_enc_usable = bool(has_nvenc and ci.hw_encoder and video_active)
        gpu_dec_usable = bool(has_nvdec and video_active)
        self.use_gpu_row.set_sensitive(gpu_enc_usable)
        self.hwaccel_decode_row.set_sensitive(gpu_dec_usable)
        self.custom_suffix_row.set_visible(s.filename_mode.startswith("Custom"))

        self.video_codec_row.set_subtitle(esc(ci.short_desc))
        preset = PRESET_BY_NAME.get(s.preset)
        if audio_only:
            role = "Audio extract"
        elif is_copy:
            role = "Video stream copy"
        else:
            role = ci.role_label
        summary = preset.summary if (preset and preset.summary) else ""
        preset_sub = f"{role} · {summary}" if (role and summary) else (role or summary)
        self.preset_row.set_subtitle(esc(preset_sub))

        # Live concise summaries on collapsed expanders
        mode_short = "Stream copy" if is_copy else "Re-encode"
        self.naming_expander.set_subtitle(esc(f"{mode_short} · {s.filename_mode}"))

        hw_bits = []
        if gpu_enc_usable and s.use_gpu:
            hw_bits.append("NVENC")
        else:
            hw_bits.append("CPU encode")
        if gpu_dec_usable and s.use_hwaccel_decode:
            hw_bits.append("NVDEC")
        hw_bits.append(f"{s.parallel_jobs} job" + ("s" if s.parallel_jobs > 1 else ""))
        self.hw_expander.set_subtitle(esc(" · ".join(hw_bits)))

        has_files = bool(self.win.input_files)
        self.add_queue_btn.set_sensitive(has_files)
        self.convert_btn.set_sensitive(has_files)
        self.convert_btn.set_label("Save Dry-Run Plan" if s.dry_run else "Convert Now")

    def show_estimate_summary(self, est, n_files: int, pending: bool) -> None:
        headline, subtitle, tooltip = estimate_summary(est, n_files, pending)
        self.estimate_headline.set_label(headline)
        self.estimate_sub.set_label(subtitle)
        self._est_box.set_tooltip_text(tooltip or None)

    def show_estimate(self, text: str) -> None:
        first, _, rest = text.partition("\n")
        self.estimate_headline.set_label(first)
        self.estimate_sub.set_label(rest.replace("\n", " · ") if rest else "")
        self._est_box.set_tooltip_text(text)

    def show_warnings(self, texts: list) -> None:
        if not texts:
            self.warning_box.set_visible(False)
            return
        self.warning_label.set_label("\n".join(texts))
        self.warning_box.set_visible(True)

    def show_compare(self, rows: list, has_infos: bool) -> None:
        for child in self._compare_children:
            self.compare_row.remove(child)
        self._compare_children = []
        self.compare_row.set_sensitive(has_infos)
        for title, subtitle in rows:
            row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle))
            self.compare_row.add_row(row)
            self._compare_children.append(row)

    def show_command(self, text: str) -> None:
        self.cmd_label.set_label(text)

    def show_files(self, files: list, media_info: dict,
                   thumbnails: dict = None, selected_path: str = None) -> None:
        """Rebuild the source media pool list."""
        thumbnails = thumbnails or {}
        self._selecting_row = True
        try:
            while True:
                row = self.files_listbox.get_row_at_index(0)
                if row is None:
                    break
                self.files_listbox.remove(row)
            self._file_rows = {}

            self.clear_btn.set_sensitive(bool(files))
            if not files:
                self.pool_summary_label.set_label("No clips added — drag & drop files anywhere")
                self.files_stack.set_visible_child_name("empty")
                return

            self.files_stack.set_visible_child_name("list")
            row_to_select = None
            for path in files:
                row_widgets = self._make_clip_row(path, media_info.get(path), thumbnails.get(path))
                row = row_widgets["row"]
                self.files_listbox.append(row)
                self._file_rows[path] = row_widgets
                if path == selected_path:
                    row_to_select = row
            if row_to_select is not None:
                self.files_listbox.select_row(row_to_select)
            self.show_files_summary(files, media_info)
        finally:
            self._selecting_row = False

    def _make_clip_row(self, path: str, info, thumb_path) -> dict:
        lb_row = Gtk.ListBoxRow()
        lb_row._media_path = path
        lb_row.set_tooltip_text(path)

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10,
                       margin_top=6, margin_bottom=6, margin_start=8, margin_end=6)

        thumb_holder = Gtk.Box(width_request=64, height_request=36,
                               halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        thumb_holder.add_css_class("thumb-box")
        thumb_holder.set_overflow(Gtk.Overflow.HIDDEN)

        pic = Gtk.Picture(width_request=64, height_request=36,
                          content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        icon = Gtk.Image(icon_name="video-x-generic-symbolic", pixel_size=18,
                         hexpand=True, vexpand=True,
                         halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        icon.add_css_class("dim-label")
        thumb_holder.append(pic)
        thumb_holder.append(icon)
        self._apply_row_thumb(pic, icon, info, thumb_path)
        hbox.append(thumb_holder)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                       hexpand=True, valign=Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=os.path.basename(path), xalign=0,
                              ellipsize=Pango.EllipsizeMode.MIDDLE)
        sub_lbl = Gtk.Label(label=describe_media(info), xalign=0,
                            ellipsize=Pango.EllipsizeMode.END)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        vbox.append(title_lbl)
        vbox.append(sub_lbl)
        hbox.append(vbox)

        remove_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
        remove_btn.add_css_class("flat")
        remove_btn.set_tooltip_text("Remove clip")
        remove_btn.connect("clicked", lambda _b, p=path: self.win.remove_file(p))
        hbox.append(remove_btn)

        lb_row.set_child(hbox)
        return {"row": lb_row, "sub": sub_lbl, "pic": pic, "icon": icon}

    def _apply_row_thumb(self, pic: Gtk.Picture, icon: Gtk.Image, info, thumb_path) -> None:
        if thumb_path and os.path.isfile(thumb_path):
            pic.set_filename(thumb_path)
            pic.set_visible(True)
            icon.set_visible(False)
        else:
            pic.set_visible(False)
            is_audio = info is not None and info.ok and info.width == 0
            icon.set_from_icon_name(
                "audio-x-generic-symbolic" if is_audio else "video-x-generic-symbolic")
            icon.set_visible(True)

    def update_file_row(self, path: str, info: MediaInfo, thumb_path: str = None) -> None:
        w = self._file_rows.get(path)
        if not w:
            return
        if info is not None:
            w["sub"].set_label(describe_media(info))
        self._apply_row_thumb(w["pic"], w["icon"], info, thumb_path)

    def show_files_summary(self, files: list, media_info: dict) -> None:
        if not files:
            self.pool_summary_label.set_label("No clips added — drag & drop files anywhere")
            return
        self.pool_summary_label.set_label(files_summary(files, media_info))

    def show_preview(self, path, info, thumb_path) -> None:
        prev_path = self._preview_path
        self._preview_path = path

        # Highlight the active row in the media pool if needed
        if path and path in self._file_rows:
            target_row = self._file_rows[path]["row"]
            if self.files_listbox.get_selected_row() is not target_row:
                self._selecting_row = True
                self.files_listbox.select_row(target_row)
                self._selecting_row = False

        if not path:
            self._release_media()
            self.player_stack.set_visible_child_name("empty")
            self.media_controls.set_visible(False)
            self.clip_bar.set_visible(False)
            return

        self.clip_bar.set_visible(True)
        self.preview_title.set_label(os.path.basename(path))
        self.preview_meta.set_label(describe_media(info))

        badge_text, badge_kind = resolve_compatibility(info)
        if badge_text:
            self.resolve_badge.set_label(badge_text)
            self.resolve_badge.remove_css_class("badge-ok")
            self.resolve_badge.remove_css_class("badge-warn")
            self.resolve_badge.add_css_class("badge-ok" if badge_kind == "ok" else "badge-warn")
            self.resolve_badge.set_visible(True)
        else:
            self.resolve_badge.set_visible(False)

        if thumb_path and os.path.isfile(thumb_path):
            self.fallback_pic.set_filename(thumb_path)

        # Only reload Gtk.MediaFile when the selected clip actually changes!
        if path != prev_path or self._media_file is None:
            self._load_media_stream(path, info)
        elif info is not None and info.ok and info.width == 0:
            self.audio_stage_label.set_label(os.path.basename(path))
            self.player_stack.set_visible_child_name("audio")
