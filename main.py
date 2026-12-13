"""Start the admin panel and its companion display window."""

import customtkinter as ctk

from database import Database
from services.queue_service import QueueService
from theme import UI_SIZES
from ui.admin_window import AdminWindow
from ui.components import DisplayWindow
from ui.login_dialog import LoginDialog


def run_application() -> None:
    """Launch the display and show the admin login dialog."""
    ctk.set_appearance_mode("light")
    root = ctk.CTk()
    root.title("Queue Control Panel - Login")
    root.geometry(
        f"{UI_SIZES['login_window_width']}x{UI_SIZES['login_window_height']}"
    )
    root.resizable(False, False)
    service = QueueService(Database())
    display = DisplayWindow(root, service)
    admin: AdminWindow | None = None

    def close_application() -> None:
        """Close both application windows."""
        display.close()
        root.destroy()

    def show_login() -> None:
        """Return to the login form and keep the display open."""
        nonlocal admin
        root.title("Queue Control Panel - Login")
        root.geometry(
            f"{UI_SIZES['login_window_width']}x{UI_SIZES['login_window_height']}"
        )
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", close_application)
        root.deiconify()
        display.window.lower(root)
        _raise_admin_window()

        def on_success() -> None:
            """Show a new admin panel after successful authentication."""
            nonlocal admin
            root.deiconify()
            root.resizable(True, True)
            admin = AdminWindow(root, service, show_login)
            _raise_admin_window()

        LoginDialog(root, service, on_success)

    def _raise_admin_window() -> None:
        """Bring the login or admin window above the display at startup."""
        root.after_idle(root.lift)
        root.after(100, root.focus_force)

    show_login()
    root.mainloop()


if __name__ == "__main__":
    run_application()
