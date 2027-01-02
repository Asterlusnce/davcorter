import gi
gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gtk

from .options import APP_ID
from .ui.window import ConverterWindow

_APP_CSS = """
.monitor-stage {
    background-color: #0d0f14;
    color: #e6e8ee;
    min-height: 270px;
}
.monitor-controls {
    background-color: alpha(@card_bg_color, 0.95);
    padding: 4px 10px;
    border-bottom: 1px solid alpha(@borders, 0.5);
}
.play-pill {
    background-color: rgba(15, 17, 23, 0.72);
    color: #ffffff;
    border-radius: 999px;
    padding: 14px;
    border: 1px solid rgba(255, 255, 255, 0.18);
}
.fallback-pill {
    border-radius: 999px;
    padding: 4px 12px;
}
.thumb-box {
    background-color: #12151c;
    border-radius: 6px;
    border: 1px solid alpha(@borders, 0.5);
}
.resolve-badge {
    border-radius: 999px;
    padding: 3px 10px;
    font-weight: 600;
}
.badge-ok {
    background-color: alpha(@success_bg_color, 0.22);
    color: @success_color;
}
.badge-warn {
    background-color: alpha(@warning_bg_color, 0.22);
    color: @warning_color;
}
.warning-box {
    background-color: alpha(@warning_bg_color, 0.16);
    border: 1px solid alpha(@warning_bg_color, 0.45);
    border-radius: 10px;
    padding: 8px 10px;
}
.inspector-footer {
    background-color: alpha(@headerbar_bg_color, 0.4);
}
"""


class ConverterApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self._css_loaded = False

    def _install_css(self) -> None:
        if self._css_loaded:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(_APP_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._css_loaded = True

    def do_activate(self):
        self._install_css()
        win = self.props.active_window or ConverterWindow(self)
        win.present()
