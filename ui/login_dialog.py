"""Minimal local administrator login dialog."""

from typing import Any, Callable

import customtkinter as ctk

from services.queue_service import QueueService
from theme import (
    BUTTON_CORNER_RADIUS,
    COLORS,
    FONT_FAMILY,
    FONT_SIZES,
    INPUT_CORNER_RADIUS,
    UI_SIZES,
)


class LoginDialog(ctk.CTkFrame):
    """Collect and verify the administrator's local credentials."""

    def __init__(
        self, parent: Any, service: QueueService, on_success: Callable[[], None]
    ) -> None:
        """Create a login window that calls ``on_success`` after authentication."""
        super().__init__(parent, fg_color=COLORS["background"], corner_radius=0)
        self.service = service
        self.on_success = on_success
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.grid(row=0, column=0, sticky="nsew")

        ctk.CTkLabel(
            self,
            text="Queue Control Panel",
            text_color=COLORS["text"],
            font=(FONT_FAMILY, FONT_SIZES["login_title"], "bold"),
        ).grid(
            row=0,
            column=0,
            padx=UI_SIZES["login_padding"],
            pady=(UI_SIZES["login_padding"], 8),
            sticky="w",
        )
        ctk.CTkLabel(
            self,
            text="Sign in to manage the service queue.",
            text_color=COLORS["muted"],
            font=(FONT_FAMILY, FONT_SIZES["body"]),
        ).grid(row=1, column=0, padx=UI_SIZES["login_padding"], pady=(0, 20), sticky="w")
        ctk.CTkLabel(
            self, text="Username", font=(FONT_FAMILY, FONT_SIZES["body"], "bold"), anchor="w"
        ).grid(
            row=2, column=0, padx=UI_SIZES["login_padding"], pady=(0, 6), sticky="ew"
        )
        self.username_entry = ctk.CTkEntry(
            self,
            height=UI_SIZES["login_entry_height"],
            corner_radius=INPUT_CORNER_RADIUS,
            font=(FONT_FAMILY, FONT_SIZES["table"]),
        )
        self.username_entry.insert(0, "admin")
        self.username_entry.grid(row=3, column=0, padx=UI_SIZES["login_padding"], sticky="ew")
        ctk.CTkLabel(
            self, text="Password", font=(FONT_FAMILY, FONT_SIZES["body"], "bold"), anchor="w"
        ).grid(
            row=4,
            column=0,
            padx=UI_SIZES["login_padding"],
            pady=(14, 6),
            sticky="ew",
        )
        self.password_entry = ctk.CTkEntry(
            self,
            height=UI_SIZES["login_entry_height"],
            corner_radius=INPUT_CORNER_RADIUS,
            show="*",
            font=(FONT_FAMILY, FONT_SIZES["table"]),
        )
        self.password_entry.grid(row=5, column=0, padx=UI_SIZES["login_padding"], sticky="ew")
        self.error_label = ctk.CTkLabel(
            self,
            text="",
            text_color=COLORS["error"],
            font=(FONT_FAMILY, FONT_SIZES["small"]),
            anchor="w",
        )
        self.error_label.grid(
            row=6, column=0, padx=UI_SIZES["login_padding"], pady=(7, 0), sticky="ew"
        )
        ctk.CTkButton(
            self,
            text="Login",
            height=UI_SIZES["login_button_height"],
            corner_radius=BUTTON_CORNER_RADIUS,
            fg_color=COLORS["primary"],
            hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, FONT_SIZES["table"], "bold"),
            command=self._submit,
        ).grid(
            row=7,
            column=0,
            padx=UI_SIZES["login_padding"],
            pady=(8, 24),
            sticky="ew",
        )
        self.bind("<Return>", lambda _event: self._submit())
        self.password_entry.bind("<Return>", lambda _event: self._submit())
        self.password_entry.after_idle(self.password_entry.focus_set)

    def _submit(self) -> None:
        if self.service.authenticate(
            self.username_entry.get().strip(), self.password_entry.get()
        ):
            self.destroy()
            self.on_success()
        else:
            self.error_label.configure(text="Username or password is incorrect.")
            self.password_entry.delete(0, "end")
            self.password_entry.focus_set()
