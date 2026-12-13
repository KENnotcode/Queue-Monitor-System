"""Queue control panel for service staff."""

import sqlite3
from datetime import datetime, timezone
from tkinter import messagebox
from typing import Any, Callable

import customtkinter as ctk

from config import (
    CLOCK_REFRESH_MS,
    FIRST_STALL,
    LAST_STALL,
    STALL_COUNT,
    WAITING_CRITICAL_MINUTES,
    WAITING_REFRESH_MS,
    WAITING_WARNING_MINUTES,
    WINDOW_ADMIN_HEIGHT,
    WINDOW_ADMIN_MIN_HEIGHT,
    WINDOW_ADMIN_MIN_WIDTH,
    WINDOW_ADMIN_WIDTH,
)
from services.queue_service import (
    DuplicateCustomerError,
    EmptyStallError,
    QueueError,
    QueueService,
    QueueSnapshot,
)
from theme import (
    ADMIN_PADDING,
    BUTTON_CORNER_RADIUS,
    COLORS,
    DISPLAY_PREVIEW_SCALE,
    FONT_FAMILY,
    FONT_SIZES,
    INPUT_CORNER_RADIUS,
    TABLE_FONT_SIZE,
    UI_SIZES,
)
from ui.components import Card, DisplayBoard, Toast


class AdminWindow:
    """Render the queue control panel and forward user actions to QueueService."""

    def __init__(
        self, root: Any, service: QueueService, on_logout: Callable[[], None]
    ) -> None:
        """Build the admin panels and subscribe them to queue changes."""
        self.root = root
        self.service = service
        self.on_logout = on_logout
        self.snapshot = service.get_snapshot()
        self._last_ui_snapshot: QueueSnapshot | None = None
        self.selected_stall = ctk.IntVar(value=2)
        self.selected_waiting_ids: set[str] = set()
        self._closed = False
        self.root.title("Queue Control Panel")
        self.root.geometry(f"{WINDOW_ADMIN_WIDTH}x{WINDOW_ADMIN_HEIGHT}")
        self.root.minsize(WINDOW_ADMIN_MIN_WIDTH, WINDOW_ADMIN_MIN_HEIGHT)
        self.root.configure(fg_color=COLORS["admin_canvas"])
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=1)
        self.toast = Toast(root)
        self.frame = ctk.CTkFrame(root, fg_color=COLORS["admin_canvas"], corner_radius=0)
        self.frame.grid(row=0, column=0, sticky="nsew")
        self.frame.grid_rowconfigure(1, weight=1)
        self.frame.grid_columnconfigure(0, weight=1)
        self._build_header()
        self._build_panels()
        self.root.bind("<space>", self._shortcut_call_next)
        self.root.bind("<KeyPress-r>", self._shortcut_recall)
        self.root.bind("<KeyPress-R>", self._shortcut_recall)
        self._unsubscribe = self.service.subscribe(self._apply_snapshot)
        self._apply_snapshot(self.snapshot)
        self._refresh_clock()
        self.root.after(WAITING_REFRESH_MS, self._refresh_waiting_time)
        self.root.protocol("WM_DELETE_WINDOW", self._logout)

    def destroy(self) -> None:
        """Unsubscribe from service updates and remove the control panel."""
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        self.frame.destroy()

    def _build_header(self) -> None:
        header = ctk.CTkFrame(
            self.frame,
            height=UI_SIZES["admin_header_height"],
            fg_color=COLORS["admin_canvas"],
            corner_radius=0,
        )
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="Queue Control Panel",
            text_color=COLORS["admin_header_text"],
            font=(FONT_FAMILY, FONT_SIZES["body"], "bold"),
            anchor="w",
        ).grid(row=0, column=0, padx=(ADMIN_PADDING, 12), sticky="w")
        self.clock_label = ctk.CTkLabel(
            header,
            text="",
            text_color=COLORS["admin_header_muted"],
            font=(FONT_FAMILY, FONT_SIZES["caption"]),
        )
        self.clock_label.grid(row=0, column=1, padx=12, sticky="e")
        self.reset_queue_button = ctk.CTkButton(
            header,
            text="Reset Queue",
            width=UI_SIZES["topbar_reset_width"],
            height=UI_SIZES["topbar_logout_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["error_background"],
            text_color=COLORS["error"],
            border_color=COLORS["error"],
            border_width=1,
            corner_radius=BUTTON_CORNER_RADIUS,
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            command=self._reset_queue,
        )
        self.reset_queue_button.grid(row=0, column=2, padx=4, pady=4)
        ctk.CTkButton(
            header,
            text="Logout",
            width=UI_SIZES["topbar_logout_width"],
            height=UI_SIZES["topbar_logout_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["lavender"],
            text_color=COLORS["text"],
            corner_radius=BUTTON_CORNER_RADIUS,
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            command=self._logout,
        ).grid(row=0, column=3, padx=(4, ADMIN_PADDING), pady=4)

    def _build_panels(self) -> None:
        content = ctk.CTkFrame(self.frame, fg_color=COLORS["admin_canvas"])
        content.grid(row=1, column=0, sticky="nsew", padx=ADMIN_PADDING, pady=(2, ADMIN_PADDING))
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=25, uniform="admin-panels")
        content.grid_columnconfigure(1, weight=49, uniform="admin-panels")
        content.grid_columnconfigure(2, weight=26, uniform="admin-panels")

        left = ctk.CTkFrame(content, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.grid_rowconfigure(1, weight=1)
        left.grid_columnconfigure(0, weight=1)
        self.call_card = Card(left, "Call customer")
        self.call_card.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        self.waiting_card = Card(left, "Waiting")
        self.waiting_card.grid(row=1, column=0, sticky="nsew")
        self.waiting_card.grid_columnconfigure(1, weight=0)
        self.waiting_card.grid_columnconfigure(2, weight=0)
        self.waiting_card.body.grid_configure(columnspan=3)

        self.stall_card = Card(content, "Stalls")
        self.stall_card.grid(row=0, column=1, sticky="nsew", padx=8)
        self.stall_card.grid_columnconfigure(1, weight=0)
        right = ctk.CTkFrame(content, fg_color="transparent")
        right.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(0, weight=3)
        right.grid_rowconfigure(1, weight=1)
        self.preview_card = Card(right, "Display preview")
        self.preview_card.grid(row=0, column=0, sticky="nsew")
        self.preview_card.grid_columnconfigure(1, weight=0)
        self.preview_card.body.grid_configure(columnspan=2)
        self.missed_card = Card(right, "Missed numbers")
        self.missed_card.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
        self.missed_card.body.grid_configure(columnspan=2)
        self._build_call_controls()
        self._build_waiting_list()
        self._build_stall_status()
        self._build_missed_panel()
        self._build_display_preview()

    def _build_call_controls(self) -> None:
        body = self.call_card.body
        body.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkLabel(
            body, text="Stall", font=(FONT_FAMILY, FONT_SIZES["small"], "bold"), anchor="w"
        ).grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.stall_menu = ctk.CTkOptionMenu(
            body,
            values=[
                f"Stall {stall_id}"
                for stall_id in range(FIRST_STALL, LAST_STALL + 1)
            ],
            command=self._selected_stall_changed,
            height=UI_SIZES["control_height"],
            fg_color=COLORS["white"],
            button_color=COLORS["white"],
            button_hover_color=COLORS["lavender"],
            text_color=COLORS["text"],
            dropdown_fg_color=COLORS["white"],
            dropdown_text_color=COLORS["text"],
            font=(FONT_FAMILY, FONT_SIZES["body"]),
        )
        self.stall_menu.set("Stall 2")
        self.stall_menu.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.call_next_button = ctk.CTkButton(
            body,
            text="Call next customer",
            height=UI_SIZES["primary_call_height"],
            fg_color=COLORS["primary"],
            hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, FONT_SIZES["table"], "bold"),
            command=self._call_next_waiting,
        )
        self.call_next_button.grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(10, 10)
        )
        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.grid(row=3, column=0, columnspan=2, sticky="ew")
        actions.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            actions,
            text="Recall",
            height=UI_SIZES["control_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["lavender"],
            text_color=COLORS["text"],
            border_color=COLORS["border"],
            border_width=1,
            font=(FONT_FAMILY, FONT_SIZES["small"], "bold"),
            command=self._recall_selected_stall,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkButton(
            actions,
            text="Clear",
            height=UI_SIZES["control_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["lavender"],
            text_color=COLORS["text"],
            border_color=COLORS["border"],
            border_width=1,
            font=(FONT_FAMILY, FONT_SIZES["small"], "bold"),
            command=self._clear_selected_stall,
        ).grid(row=0, column=1, sticky="ew", padx=4)
        ctk.CTkButton(
            actions,
            text="Missed",
            height=UI_SIZES["control_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["error_background"],
            text_color=COLORS["error"],
            border_color=COLORS["error"],
            border_width=1,
            font=(FONT_FAMILY, FONT_SIZES["small"], "bold"),
            command=self._mark_selected_missed,
        ).grid(row=0, column=2, sticky="ew", padx=(4, 0))
        shortcuts = ctk.CTkFrame(body, fg_color="transparent")
        shortcuts.grid(row=4, column=0, columnspan=2, sticky="w", pady=(10, 0))
        for column, (key, label) in enumerate((("Space", "call next"), ("R", "recall"))):
            ctk.CTkLabel(
                shortcuts,
                text=key,
                fg_color=COLORS["idle"],
                text_color=COLORS["text"],
                corner_radius=UI_SIZES["keycap_radius"],
                font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                padx=6,
                pady=2,
            ).grid(row=0, column=column * 2, padx=(0, 5 if column == 0 else 0))
            ctk.CTkLabel(
                shortcuts,
                text=label,
                text_color=COLORS["muted"],
                font=(FONT_FAMILY, FONT_SIZES["caption"]),
            ).grid(row=0, column=column * 2 + 1, padx=(0, 14))

    def _build_waiting_list(self) -> None:
        body = self.waiting_card.body
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        self.waiting_count_label = ctk.CTkLabel(
            self.waiting_card,
            text="0",
            width=UI_SIZES["waiting_count_size"],
            height=UI_SIZES["waiting_count_size"],
            fg_color=COLORS["idle"],
            text_color=COLORS["muted"],
            corner_radius=UI_SIZES["waiting_count_size"],
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
        )
        self.waiting_count_label.grid(row=0, column=1, padx=(0, 8), pady=(16, 10))
        ctk.CTkButton(
            self.waiting_card,
            text="+ Add customer",
            width=UI_SIZES["waiting_add_width"],
            height=UI_SIZES["waiting_add_height"],
            fg_color=COLORS["white"],
            hover_color=COLORS["lavender"],
            text_color=COLORS["text"],
            border_color=COLORS["border"],
            border_width=1,
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            command=self._add_waiting_customer,
        ).grid(row=0, column=2, padx=(0, 16), pady=(16, 10))
        self.waiting_rows = ctk.CTkScrollableFrame(
            body, fg_color="transparent", corner_radius=0
        )
        self.waiting_rows.grid(row=0, column=0, sticky="nsew")
        self.waiting_rows.grid_columnconfigure(0, weight=1)
        self.waiting_row_widgets: dict[str, dict[str, Any]] = {}
        self.waiting_empty_label = ctk.CTkLabel(
            self.waiting_rows,
            text="No customers waiting.",
            text_color=COLORS["muted"],
            font=(FONT_FAMILY, FONT_SIZES["small"]),
            anchor="w",
        )

    def _build_stall_status(self) -> None:
        body = self.stall_card.body
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        self.stall_count_label = ctk.CTkLabel(
            self.stall_card,
            text=f"0 serving · {STALL_COUNT} idle",
            text_color=COLORS["muted"],
            font=(FONT_FAMILY, FONT_SIZES["caption"]),
        )
        self.stall_count_label.grid(row=0, column=1, padx=(0, 16), pady=(16, 10), sticky="e")
        self.stall_rows = ctk.CTkFrame(
            body, fg_color="transparent", corner_radius=0
        )
        self.stall_rows.grid(row=0, column=0, sticky="nsew")
        for column in range(UI_SIZES["stall_grid_columns"]):
            self.stall_rows.grid_columnconfigure(column, weight=1, uniform="stall-column")
        for row in range(UI_SIZES["stall_grid_rows"]):
            self.stall_rows.grid_rowconfigure(
                row, weight=1, minsize=UI_SIZES["stall_tile_min_height"]
            )
        self.stall_tile_widgets: dict[int, dict[str, Any]] = {}

    def _build_missed_panel(self) -> None:
        body = self.missed_card.body
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        self.missed_rows = ctk.CTkScrollableFrame(
            body, fg_color="transparent", corner_radius=0
        )
        self.missed_rows.grid(row=0, column=0, sticky="nsew")
        self.missed_row_widgets: dict[str, dict[str, Any]] = {}
        self.missed_empty_label = ctk.CTkLabel(
            self.missed_rows,
            text=(
                "No missed numbers. When a customer is marked missed, "
                "they appear here with a Requeue button."
            ),
            text_color=COLORS["muted"],
            font=(FONT_FAMILY, FONT_SIZES["small"]),
            anchor="w",
            justify="left",
            wraplength=UI_SIZES["missed_empty_wrap"],
        )

    def _build_display_preview(self) -> None:
        live_badge = ctk.CTkLabel(
            self.preview_card,
            text="Live",
            fg_color=COLORS["serving_background"],
            text_color=COLORS["serving_text"],
            corner_radius=12,
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            padx=10,
            pady=3,
        )
        live_badge.grid(row=0, column=1, padx=(0, 16), pady=(16, 10))
        preview_body = self.preview_card.body
        preview_body.grid_rowconfigure(0, weight=1, minsize=150)
        preview_body.grid_columnconfigure(0, weight=1)
        self.preview_board = DisplayBoard(preview_body, scale=DISPLAY_PREVIEW_SCALE)
        self.preview_board.grid(row=0, column=0, sticky="nsew")
        settings = ctk.CTkFrame(preview_body, fg_color="transparent")
        settings.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        settings.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            settings,
            text="Board title",
            text_color=COLORS["text"],
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 5))
        self.title_entry = ctk.CTkEntry(
            settings,
            placeholder_text="Display title",
            height=UI_SIZES["preview_control_height"],
            corner_radius=INPUT_CORNER_RADIUS,
            font=(FONT_FAMILY, FONT_SIZES["caption"]),
        )
        self.title_entry.grid(row=1, column=0, sticky="ew", padx=(0, 5))
        ctk.CTkButton(
            settings,
            text="Save",
            width=UI_SIZES["preview_save_width"],
            height=UI_SIZES["preview_control_height"],
            fg_color=COLORS["primary"],
            hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
            command=self._save_title,
        ).grid(row=1, column=1)
        self.sound_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            settings,
            text="Play call sound",
            variable=self.sound_var,
            text_color=COLORS["text"],
            font=(FONT_FAMILY, FONT_SIZES["caption"]),
            checkbox_width=17,
            checkbox_height=17,
            command=self._save_sound_setting,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def _apply_snapshot(self, snapshot: QueueSnapshot) -> None:
        if self._closed:
            return
        previous = self._last_ui_snapshot
        waiting_changed = previous is None or previous.waiting != snapshot.waiting
        stalls_changed = previous is None or previous.stalls != snapshot.stalls
        missed_changed = previous is None or previous.missed != snapshot.missed
        title_changed = previous is None or previous.display_title != snapshot.display_title
        self.snapshot = snapshot
        waiting_ids = {record.customer_id for record in snapshot.waiting}
        self.selected_waiting_ids.intersection_update(waiting_ids)
        self.call_next_button.configure(
            text=(
                f"Call selected ({len(self.selected_waiting_ids)})"
                if self.selected_waiting_ids
                else "Call next customer"
            )
        )
        if waiting_changed:
            count_text = str(len(snapshot.waiting))
            self.waiting_count_label.configure(
                text=count_text,
                width=max(
                    UI_SIZES["waiting_count_size"],
                    len(count_text) * UI_SIZES["waiting_count_digit_width"]
                    + UI_SIZES["waiting_count_horizontal_padding"],
                ),
            )
            self._render_waiting(snapshot)
        if stalls_changed:
            serving_count = sum(
                stall.customer_id is not None for stall in snapshot.stalls
            )
            idle_count = len(snapshot.stalls) - serving_count
            self.stall_count_label.configure(
                text=f"{serving_count} serving · {idle_count} idle"
            )
            self._render_stalls(snapshot)
        self.preview_board.refresh(snapshot)
        if missed_changed:
            self._render_missed(snapshot)
        if title_changed and self.title_entry.get() != snapshot.display_title:
            self.title_entry.delete(0, "end")
            self.title_entry.insert(0, snapshot.display_title)
        if previous is None or previous.sound_enabled != snapshot.sound_enabled:
            self.sound_var.set(snapshot.sound_enabled)
        self._last_ui_snapshot = snapshot

    def _render_waiting(self, snapshot: QueueSnapshot) -> None:
        waiting_ids = {record.customer_id for record in snapshot.waiting}
        for customer_id in set(self.waiting_row_widgets) - waiting_ids:
            widgets = self.waiting_row_widgets.pop(customer_id)
            widgets["row"].destroy()
            widgets["divider"].destroy()

        if not snapshot.waiting:
            self.waiting_empty_label.grid(
                row=0, column=0, sticky="ew", padx=8, pady=18
            )
            return
        self.waiting_empty_label.grid_remove()

        for index, record in enumerate(snapshot.waiting):
            widgets = self.waiting_row_widgets.get(record.customer_id)
            if widgets is None:
                row = ctk.CTkFrame(
                    self.waiting_rows,
                    fg_color=COLORS["white"],
                    corner_radius=0,
                )
                row.grid_columnconfigure(1, weight=1)
                selected_var = ctk.BooleanVar(value=False)
                ctk.CTkCheckBox(
                    row,
                    text="",
                    width=22,
                    checkbox_width=18,
                    checkbox_height=18,
                    variable=selected_var,
                    command=lambda customer_id=record.customer_id, variable=selected_var: (
                        self._toggle_waiting_selection(customer_id, variable.get())
                    ),
                ).grid(row=0, column=0, padx=(5, 2), pady=5)
                details = ctk.CTkFrame(row, fg_color="transparent")
                details.grid(row=0, column=1, sticky="w", padx=(0, 5), pady=5)
                customer_label = ctk.CTkLabel(
                    details,
                    text=record.customer_id,
                    text_color=COLORS["text"],
                    font=(FONT_FAMILY, TABLE_FONT_SIZE, "bold"),
                    anchor="w",
                )
                customer_label.grid(row=0, column=0, sticky="w")
                next_label = ctk.CTkLabel(
                    details,
                    text="Next in line",
                    text_color=COLORS["muted"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"]),
                    anchor="w",
                )
                wait_label = ctk.CTkLabel(
                    row,
                    text="",
                    width=UI_SIZES["wait_chip_min_width"],
                    height=UI_SIZES["wait_chip_height"],
                    corner_radius=UI_SIZES["wait_chip_radius"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                )
                wait_label.grid(row=0, column=2, padx=(0, 4), pady=5)
                call_button = ctk.CTkButton(
                    row,
                    text="Call",
                    width=UI_SIZES["waiting_call_width"],
                    height=UI_SIZES["waiting_call_height"],
                    fg_color=COLORS["primary"],
                    hover_color=COLORS["primary_hover"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                    command=lambda customer_id=record.customer_id: self._call_waiting(customer_id),
                )
                call_button.grid(row=0, column=3, padx=(3, 5), pady=5)
                divider = ctk.CTkFrame(
                    self.waiting_rows,
                    height=1,
                    fg_color=COLORS["border"],
                )
                widgets = {
                    "row": row,
                    "selected_var": selected_var,
                    "next_label": next_label,
                    "wait_label": wait_label,
                    "divider": divider,
                }
                self.waiting_row_widgets[record.customer_id] = widgets

            widgets["selected_var"].set(
                record.customer_id in self.selected_waiting_ids
            )
            if index == 0:
                widgets["next_label"].grid(row=1, column=0, sticky="w")
            else:
                widgets["next_label"].grid_remove()
            wait_minutes = self._waiting_minutes(record.added_at)
            wait_bg, wait_fg = self._waiting_chip_colors(wait_minutes)
            widgets["wait_label"].configure(
                text=f"{wait_minutes} min",
                fg_color=wait_bg,
                text_color=wait_fg,
            )
            widgets["row"].grid(
                row=index * 2, column=0, sticky="ew", pady=(0, 3)
            )
            if index < len(snapshot.waiting) - 1:
                widgets["divider"].grid(
                    row=index * 2 + 1, column=0, sticky="ew"
                )
            else:
                widgets["divider"].grid_remove()

    def _render_stalls(self, snapshot: QueueSnapshot) -> None:
        for index, record in enumerate(snapshot.stalls):
            is_selected = record.stall_id == self.selected_stall.get()
            is_serving = record.customer_id is not None
            widgets = self.stall_tile_widgets.get(record.stall_id)
            if widgets is None:
                row_index = index // UI_SIZES["stall_grid_columns"]
                column_index = index % UI_SIZES["stall_grid_columns"]
                row = ctk.CTkFrame(
                    self.stall_rows,
                    fg_color=COLORS["white"],
                    corner_radius=UI_SIZES["stall_tile_radius"],
                )
                row.grid(
                    row=row_index,
                    column=column_index,
                    sticky="nsew",
                    padx=UI_SIZES["stall_tile_padding"],
                    pady=UI_SIZES["stall_tile_padding"],
                )
                row.grid_columnconfigure(0, weight=1)
                row.grid_rowconfigure(1, weight=1)
                row.bind(
                    "<Button-1>",
                    lambda _event, stall_id=record.stall_id: self._select_stall(stall_id),
                )
                heading = ctk.CTkFrame(row, fg_color="transparent")
                heading.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 0))
                heading.grid_columnconfigure(0, weight=1)
                heading.bind(
                    "<Button-1>",
                    lambda _event, stall_id=record.stall_id: self._select_stall(stall_id),
                )
                stall_label = ctk.CTkLabel(
                    heading,
                    text=f"Stall {record.stall_id}",
                    text_color=COLORS["muted"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                    anchor="w",
                )
                stall_label.grid(row=0, column=0, sticky="w")
                status_label = ctk.CTkLabel(
                    heading,
                    text="Idle",
                    corner_radius=UI_SIZES["stall_status_padding"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                    padx=UI_SIZES["stall_status_padding"],
                    pady=3,
                )
                status_label.grid(row=0, column=1, sticky="e")
                queue_frame = ctk.CTkScrollableFrame(
                    row,
                    fg_color="transparent",
                    corner_radius=0,
                )
                queue_frame.grid(
                    row=1, column=0, sticky="ew", padx=12, pady=(4, 0)
                )
                for column in range(UI_SIZES["stall_queue_columns"]):
                    queue_frame.grid_columnconfigure(
                        column, weight=1, uniform=f"stall-{record.stall_id}-queue"
                    )
                empty_queue_label = ctk.CTkLabel(
                    queue_frame,
                    text="—",
                    text_color=COLORS["idle_tile_text"],
                    font=(FONT_FAMILY, UI_SIZES["stall_queue_font"], "bold"),
                    anchor="w",
                )
                empty_queue_label.grid(
                    row=0,
                    column=0,
                    columnspan=UI_SIZES["stall_queue_columns"],
                    sticky="w",
                )
                clear_button = ctk.CTkButton(
                    row,
                    text="Ready",
                    width=UI_SIZES["stall_clear_width"],
                    height=UI_SIZES["stall_clear_height"],
                    fg_color="transparent",
                    hover_color=COLORS["lavender"],
                    font=(FONT_FAMILY, FONT_SIZES["caption"], "bold"),
                    anchor="w",
                    command=lambda stall_id=record.stall_id: self._select_and_clear(stall_id),
                )
                clear_button.grid(row=2, column=0, sticky="w", padx=8, pady=(0, 8))
                for widget in (stall_label, status_label, queue_frame, empty_queue_label):
                    widget.bind(
                        "<Button-1>",
                        lambda _event, stall_id=record.stall_id: self._select_stall(stall_id),
                    )
                widgets = {
                    "row": row,
                    "status": status_label,
                    "queue": queue_frame,
                    "queue_empty": empty_queue_label,
                    "queue_items": [],
                    "clear": clear_button,
                }
                self.stall_tile_widgets[record.stall_id] = widgets

            customer_ids = record.customer_ids or (
                (record.customer_id,) if record.customer_id else ()
            )
            widgets["row"].configure(
                border_color=COLORS["primary"] if is_selected else COLORS["border"],
                border_width=2 if is_selected else 1,
            )
            widgets["status"].configure(
                text="Serving" if is_serving else "Idle",
                text_color=COLORS["serving_text"] if is_serving else COLORS["idle_text"],
                fg_color=COLORS["serving_background"] if is_serving else COLORS["idle"],
            )
            queue_items = widgets["queue_items"]
            queue_columns = UI_SIZES["stall_queue_columns"]
            for _ in range(len(queue_items), len(customer_ids)):
                customer_label = ctk.CTkLabel(
                    widgets["queue"],
                    text="",
                    text_color=COLORS["text"],
                    font=(FONT_FAMILY, UI_SIZES["stall_queue_font"], "bold"),
                    anchor="w",
                )
                customer_label.bind(
                    "<Button-1>",
                    lambda _event, stall_id=record.stall_id: self._select_stall(stall_id),
                )
                queue_items.append(customer_label)
            for item_index, customer_id in enumerate(customer_ids):
                customer_label = queue_items[item_index]
                customer_label.configure(
                    text=customer_id,
                    text_color=COLORS["text"],
                )
                customer_label.grid(
                    row=item_index // queue_columns,
                    column=item_index % queue_columns,
                    sticky="w",
                    padx=(0, UI_SIZES["stall_queue_column_padding"]),
                    pady=UI_SIZES["stall_queue_row_padding"],
                )
            for customer_label in queue_items[len(customer_ids):]:
                customer_label.grid_remove()
            if customer_ids:
                widgets["queue_empty"].grid_remove()
            else:
                widgets["queue_empty"].grid(
                    row=0,
                    column=0,
                    columnspan=queue_columns,
                    sticky="w",
                )
            widgets["clear"].configure(
                text="Clear" if is_serving else "Ready",
                text_color=COLORS["primary"] if is_serving else COLORS["muted"],
                state="normal" if is_serving else "disabled",
            )

    def _render_missed(self, snapshot: QueueSnapshot) -> None:
        missed_by_id = {record.customer_id: record for record in snapshot.missed}
        for customer_id in set(self.missed_row_widgets) - set(missed_by_id):
            self.missed_row_widgets.pop(customer_id)["row"].destroy()

        if not snapshot.missed:
            self.missed_empty_label.grid(
                row=0, column=0, sticky="ew", padx=8, pady=8
            )
            return
        self.missed_empty_label.grid_remove()
        for index, record in enumerate(snapshot.missed):
            widgets = self.missed_row_widgets.get(record.customer_id)
            if widgets is None:
                row = ctk.CTkFrame(
                    self.missed_rows,
                    fg_color=COLORS["lavender"],
                    corner_radius=BUTTON_CORNER_RADIUS,
                )
                row.grid_columnconfigure(0, weight=1)
                customer_label = ctk.CTkLabel(
                    row,
                    text=record.customer_id,
                    text_color=COLORS["text"],
                    font=(FONT_FAMILY, FONT_SIZES["body"], "bold"),
                    anchor="w",
                )
                customer_label.grid(
                    row=0, column=0, padx=10, pady=7, sticky="ew"
                )
                recall_button = ctk.CTkButton(
                    row,
                    text="Requeue",
                    width=UI_SIZES["missed_recall_width"],
                    height=UI_SIZES["missed_action_height"],
                    fg_color=COLORS["primary"],
                    hover_color=COLORS["primary_hover"],
                    font=(FONT_FAMILY, FONT_SIZES["micro"], "bold"),
                    command=lambda customer_id=record.customer_id: self._recall_missed(customer_id),
                )
                recall_button.grid(row=0, column=1, padx=(3, 4), pady=5)
                remove_button = ctk.CTkButton(
                    row,
                    text="Remove",
                    width=UI_SIZES["missed_remove_width"],
                    height=UI_SIZES["missed_action_height"],
                    fg_color=COLORS["white"],
                    hover_color=COLORS["error_background"],
                    text_color=COLORS["error"],
                    border_color=COLORS["error"],
                    border_width=1,
                    font=(FONT_FAMILY, FONT_SIZES["micro"]),
                    command=lambda customer_id=record.customer_id: self._remove_missed(customer_id),
                )
                remove_button.grid(row=0, column=2, padx=(0, 6), pady=5)
                widgets = {"row": row}
                self.missed_row_widgets[record.customer_id] = widgets
            widgets["row"].grid(
                row=index, column=0, sticky="ew", pady=(0, 6)
            )

    def _call_next_waiting(self) -> None:
        customer_ids = [
            record.customer_id
            for record in self.snapshot.waiting
            if record.customer_id in self.selected_waiting_ids
        ]
        if not customer_ids and self.snapshot.waiting:
            customer_ids = [self.snapshot.waiting[0].customer_id]
        if not customer_ids:
            self._show_error(QueueError("Add a customer to the waiting list first."))
            return
        self._call_waiting_group(customer_ids)

    def _toggle_waiting_selection(self, customer_id: str, selected: bool) -> None:
        if selected:
            self.selected_waiting_ids.add(customer_id)
        else:
            self.selected_waiting_ids.discard(customer_id)
        self.call_next_button.configure(
            text=(
                f"Call selected ({len(self.selected_waiting_ids)})"
                if self.selected_waiting_ids
                else "Call next customer"
            )
        )

    def _shortcut_call_next(self, _event: Any = None) -> str | None:
        focused = self.root.focus_get()
        if focused is not None and focused.winfo_class() in ("Entry", "TEntry"):
            return None
        self._call_next_waiting()
        return "break"

    def _shortcut_recall(self, _event: Any = None) -> str | None:
        focused = self.root.focus_get()
        if focused is not None and focused.winfo_class() in ("Entry", "TEntry"):
            return None
        self._recall_selected_stall()
        return "break"

    def _add_waiting_customer(self) -> None:
        try:
            customer_id, _snapshot = self.service.add_generated_customer()
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
            return
        self._show_success(f"{customer_id} added to the waiting list.")

    def _call_waiting(self, customer_id: str) -> None:
        self._call_waiting_group([customer_id])

    def _call_waiting_group(self, customer_ids: list[str]) -> None:
        stall_id = self.selected_stall.get()
        try:
            self.service.call_waiting_group(stall_id, customer_ids)
        except DuplicateCustomerError as error:
            self._show_warning(str(error))
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            joined_ids = ", ".join(customer_ids)
            verb = "is" if len(customer_ids) == 1 else "are"
            self._show_success(
                f"{joined_ids} {verb} now being served at Stall {stall_id}."
            )

    def _recall_missed(self, customer_id: str) -> None:
        stall_id = self.selected_stall.get()
        try:
            self.service.recall_missed(customer_id, stall_id)
        except DuplicateCustomerError as error:
            self._show_warning(str(error))
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success(f"{customer_id} recalled to Stall {stall_id}.")

    def _recall_selected_stall(self) -> None:
        stall_id = self.selected_stall.get()
        try:
            self.service.recall_stall(stall_id)
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            customer_ids = self._current_customers(stall_id)
            self._show_success(
                f"{', '.join(customer_ids)} recalled at Stall {stall_id}."
            )

    def _clear_selected_stall(self) -> None:
        self._clear_stall(self.selected_stall.get())

    def _clear_stall(self, stall_id: int) -> None:
        customer_id = self._current_customer(stall_id)
        if customer_id is None:
            self._show_error(EmptyStallError(f"Stall {stall_id} is already idle."))
            return
        customer_ids = self._current_customers(stall_id)
        customers_text = ", ".join(customer_ids)
        if not messagebox.askyesno(
            "Clear Stall",
            f"Clear Stall {stall_id} and remove {customers_text} from the active queue?",
            parent=self.root,
        ):
            return
        try:
            self.service.clear_stall(stall_id)
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success(f"Stall {stall_id} cleared.")

    def _mark_selected_missed(self) -> None:
        stall_id = self.selected_stall.get()
        customer_ids = self._current_customers(stall_id)
        try:
            self.service.mark_missed(stall_id)
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success(
                f"{', '.join(customer_ids)} moved to Missed Numbers."
            )

    def _remove_missed(self, customer_id: str) -> None:
        if not messagebox.askyesno(
            "Remove Missed Number",
            f"Permanently remove {customer_id} from Missed Numbers?",
            parent=self.root,
        ):
            return
        try:
            self.service.remove_missed(customer_id)
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success(f"{customer_id} removed from Missed Numbers.")

    def _reset_queue(self) -> None:
        if not messagebox.askyesno(
            "Reset Queue",
            "This will remove every customer from all stalls, Waiting, and Missed "
            "Numbers, and restart customer IDs at C001. Continue?",
            parent=self.root,
        ):
            return
        try:
            self.service.reset_queue()
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success("Queue reset. The next customer ID will be C001.")

    def _save_title(self) -> None:
        try:
            self.service.set_display_title(self.title_entry.get())
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            self._show_success("Display title saved.")

    def _save_sound_setting(self) -> None:
        try:
            self.service.set_sound_enabled(self.sound_var.get())
        except (QueueError, sqlite3.Error) as error:
            self._show_error(error)
        else:
            state = "enabled" if self.sound_var.get() else "disabled"
            self._show_success(f"Call sound {state}.")

    def _current_customer(self, stall_id: int) -> str | None:
        stall = next((item for item in self.snapshot.stalls if item.stall_id == stall_id), None)
        return stall.customer_id if stall else None

    def _current_customers(self, stall_id: int) -> tuple[str, ...]:
        stall = next((item for item in self.snapshot.stalls if item.stall_id == stall_id), None)
        if stall is None:
            return ()
        return stall.customer_ids or ((stall.customer_id,) if stall.customer_id else ())

    def _selected_stall_changed(self, value: str) -> None:
        try:
            self._select_stall(int(value.rsplit(" ", 1)[1]))
        except (IndexError, ValueError):
            self._show_error(QueueError("Select a valid stall."))

    def _select_stall(self, stall_id: int) -> None:
        if not FIRST_STALL <= stall_id <= LAST_STALL:
            return
        self.selected_stall.set(stall_id)
        self.stall_menu.set(f"Stall {stall_id}")
        self._render_stalls(self.snapshot)

    def _select_and_clear(self, stall_id: int) -> None:
        self._select_stall(stall_id)
        self._clear_stall(stall_id)

    def _waiting_minutes(self, added_at: str) -> int:
        try:
            created = datetime.fromisoformat(added_at)
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            return max(
                0,
                int((datetime.now(timezone.utc) - created).total_seconds() // 60),
            )
        except ValueError:
            return 0

    def _waiting_chip_colors(self, minutes: int) -> tuple[str, str]:
        if minutes >= WAITING_CRITICAL_MINUTES:
            return COLORS["wait_critical_background"], COLORS["wait_critical_text"]
        if minutes >= WAITING_WARNING_MINUTES:
            return COLORS["wait_warning_background"], COLORS["wait_warning_text"]
        return COLORS["wait_fresh_background"], COLORS["wait_fresh_text"]

    def _refresh_clock(self) -> None:
        if self._closed:
            return
        self.clock_label.configure(
            text=datetime.now().astimezone().strftime("%a, %d %b %Y, %I:%M %p")
        )
        self.root.after(CLOCK_REFRESH_MS, self._refresh_clock)

    def _refresh_waiting_time(self) -> None:
        if self._closed:
            return
        self._render_waiting(self.snapshot)
        self.root.after(WAITING_REFRESH_MS, self._refresh_waiting_time)

    def _show_success(self, message: str) -> None:
        self.toast.show(message)

    def _show_warning(self, message: str) -> None:
        messagebox.showwarning("Queue Warning", message, parent=self.root)

    def _show_error(self, error: Exception) -> None:
        self.toast.show(str(error), error=True)

    def _logout(self) -> None:
        if self._closed:
            return
        self.destroy()
        self.on_logout()
