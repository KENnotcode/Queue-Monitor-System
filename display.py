"""Run the queue display without opening the admin application."""

import customtkinter as ctk

from database import Database
from services.queue_service import QueueService
from ui.components import DisplayWindow


def run_display() -> None:
    """Open the standalone board and poll the shared SQLite database."""
    ctk.set_appearance_mode("light")
    root = ctk.CTk()
    service = QueueService(Database())
    DisplayWindow(root, service, use_parent=True)
    root.mainloop()


if __name__ == "__main__":
    run_display()
