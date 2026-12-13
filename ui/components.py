"""Reusable interface components for queue management and display."""

import logging
import queue
import sqlite3
import threading
import tkinter as tk
from datetime import datetime, timezone
from typing import Any, Callable

import customtkinter as ctk

from config import (
    DISPLAY_EVENT_POLL_MS,
    DISPLAY_POLL_MS,
    WINDOW_DISPLAY_HEIGHT,
    WINDOW_DISPLAY_WIDTH,
)
from services.queue_service import QueueService, QueueSnapshot
from theme import (
    COLORS,
    DISPLAY_COLORS,
    DISPLAY_FONT_SIZES,
    DISPLAY_LAYOUT,
    FONT_FAMILY,
    FONT_SIZES,
    CARD_BORDER_WIDTH,
    CARD_CORNER_RADIUS,
    BUTTON_CORNER_RADIUS,
)

LOGGER = logging.getLogger(__name__)


class Card(ctk.CTkFrame):
    """A lightly outlined admin panel with a title and content frame."""

    def __init__(self, master: Any, title: str, **kwargs: Any) -> None:
        """Create a titled card and expose its inner content frame as ``body``."""
        super().__init__(
            master,
            fg_color=COLORS["white"],
            border_color=COLORS["border"],
            border_width=CARD_BORDER_WIDTH,
            corner_radius=CARD_CORNER_RADIUS,
            **kwargs,
        )
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self.title_label = ctk.CTkLabel(
            self,
            text=title,
            text_color=COLORS["text"],
            font=(FONT_FAMILY, FONT_SIZES["card_title"], "bold"),
            anchor="w",
        )
        self.title_label.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 10))
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)


class Toast:
    """Show brief status feedback without interrupting the admin workflow."""

    def __init__(self, parent: Any) -> None:
        """Prepare a status label attached to the supplied window."""
        self.parent = parent
        self.label = ctk.CTkLabel(
            parent,
            text="",
            text_color=COLORS["white"],
            fg_color=COLORS["primary"],
            corner_radius=BUTTON_CORNER_RADIUS,
            font=(FONT_FAMILY, FONT_SIZES["body"], "bold"),
            padx=14,
            pady=9,
        )
        self._after_id: str | None = None

    def show(self, message: str, error: bool = False) -> None:
        """Display a message and hide it after a short interval."""
        from config import TOAST_DURATION_MS

        self.label.configure(
            text=message,
            fg_color=COLORS["error"] if error else COLORS["primary"],
        )
        self.label.place(relx=0.5, rely=0.975, anchor="s")
        self.label.lift()
        if self._after_id is not None:
            self.parent.after_cancel(self._after_id)
        self._after_id = self.parent.after(TOAST_DURATION_MS, self._hide)

    def _hide(self) -> None:
        self.label.place_forget()
        self._after_id = None


class DisplayBoard(ctk.CTkFrame):
    """Responsive service-center display shared by the TV and admin preview."""

    def __init__(self, master: Any, scale: float = 1.0) -> None:
        """Build the reusable board at the requested relative scale."""
        super().__init__(master, fg_color=DISPLAY_COLORS["background_left"], corner_radius=0)
        self.scale = scale
        self._resize_after: str | None = None
        self._snapshot: QueueSnapshot | None = None
        self._render_state: tuple[Any, ...] | None = None
        self._background_size: tuple[int, int] | None = None
        self._clock_after: str | None = None
        self._date_item: int | None = None
        self._clock_item: int | None = None
        self.canvas = tk.Canvas(
            self,
            background=DISPLAY_COLORS["background_left"],
            highlightthickness=0,
            borderwidth=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._schedule_resize)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._clock_after = self.after(1_000, self._tick_clock)

    def refresh(self, snapshot: QueueSnapshot) -> None:
        """Render current serving, queue summaries, recent calls, and footer."""
        render_state = (
            snapshot.display_title,
            snapshot.stalls,
            snapshot.waiting,
            snapshot.highlighted_stall,
        )
        if render_state == self._render_state:
            self._snapshot = snapshot
            return
        self._snapshot = snapshot
        self._render_state = render_state
        self._render()

    def _schedule_resize(self, _event: Any = None) -> None:
        if self._resize_after is not None:
            self.after_cancel(self._resize_after)
        self._resize_after = self.after(80, self._render)

    def _render(self) -> None:
        self._resize_after = None
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if width < 100 or height < 100:
            return
        if self._background_size != (width, height):
            self._draw_background(width, height)
            self._background_size = (width, height)
        self.canvas.delete("content")
        self._draw_content(width, height)

    def _draw_background(self, width: int, height: int) -> None:
        self.canvas.delete("background")
        left = self._hex_color(DISPLAY_COLORS["background_left"])
        right = self._hex_color(DISPLAY_COLORS["background_right"])
        strip_count = min(220, max(80, width // 8))
        strip_width = width / strip_count
        for index in range(strip_count):
            ratio = index / max(strip_count - 1, 1)
            color = "#" + "".join(
                f"{round(left[channel] + (right[channel] - left[channel]) * ratio):02X}"
                for channel in range(3)
            )
            x = index * strip_width
            self.canvas.create_rectangle(
                x,
                0,
                x + strip_width + 1,
                height,
                fill=color,
                outline=color,
                tags=("background",),
            )

    def _draw_content(self, width: int, height: int) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            return
        colors = DISPLAY_COLORS
        viewport_scale = self._viewport_scale(width, height)
        content_width = min(
            int(width * DISPLAY_LAYOUT["content_width"]),
            int(DISPLAY_LAYOUT["content_max_width"] * viewport_scale),
        )
        content_left = (width - content_width) / 2
        scale = self._layout_scale(width, height)
        font_size = lambda key: max(8, int(DISPLAY_FONT_SIZES[key] * scale))
        ticker_height = int(height * DISPLAY_LAYOUT["ticker_height"])
        self.canvas.create_rectangle(
            0, 0, width, ticker_height, fill=colors["announcement"], outline="",
            tags=("content",),
        )
        self._text(
            width / 2,
            ticker_height / 2,
            "INFO  Welcome to our Service Center • Please have your queue number ready • Thank you for your patience •",
            font_size("ticker"),
            tags=("content",),
        )
        self._text(
            width / 2,
            height * DISPLAY_LAYOUT["header_title_y"],
            snapshot.display_title,
            font_size("title"),
            bold=True,
            tags=("content",),
        )
        self._text(
            width / 2,
            height * DISPLAY_LAYOUT["header_subtitle_y"],
            "Queue Management System",
            font_size("subtitle"),
            tags=("content",),
        )

        card_top = height * DISPLAY_LAYOUT["current_card_top"]
        card_bottom = card_top + height * DISPLAY_LAYOUT["current_card_height"]
        self._rounded_rectangle(
            content_left - 2,
            card_top - 2,
            content_left + content_width + 2,
            card_bottom + 2,
            radius=max(8, int(16 * scale)),
            fill=colors["panel"],
            outline=colors["panel_border"],
            line_width=max(1, int(2 * scale)),
            tags=("content",),
        )
        active = next(
            (
                stall
                for stall in snapshot.stalls
                if stall.stall_id == snapshot.highlighted_stall and stall.customer_id
            ),
            None,
        )
        self._text(
            width / 2,
            card_top
            + (card_bottom - card_top) * DISPLAY_LAYOUT["current_caption_y"],
            "NOW SERVING",
            font_size("current_caption"),
            bold=True,
            color=colors["gold"],
            tags=("content",),
        )
        current_customer_ids = (
            active.customer_ids or (active.customer_id,) if active else ()
        )
        if len(current_customer_ids) > 1:
            self._draw_current_group(
                current_customer_ids,
                width / 2,
                card_top,
                card_bottom - card_top,
                content_width,
                scale,
            )
        else:
            self._text(
                width / 2,
                card_top
                + (card_bottom - card_top) * DISPLAY_LAYOUT["current_id_y"],
                current_customer_ids[0] if current_customer_ids else "—",
                font_size("current_id"),
                bold=True,
                color=colors["gold"],
                width=max(20, content_width - 32),
                tags=("content",),
            )
        instruction = (
            f"Please proceed to STALL {active.stall_id}"
            if active
            else "Please wait for your queue number"
        )
        self._text(
            width / 2,
            card_top
            + (card_bottom - card_top) * DISPLAY_LAYOUT["current_instruction_y"],
            instruction,
            font_size("instruction"),
            color=colors["white"],
            tags=("content",),
        )

        self._draw_stats(snapshot, content_left, content_width, height, scale)
        self._draw_recent(snapshot, content_left, content_width, height, scale)
        self._draw_waiting_queue(snapshot, content_left, content_width, height, scale)
        self._draw_footer(width, height, scale)

    def _draw_current_group(
        self,
        customer_ids: tuple[str, ...],
        center_x: float,
        card_top: float,
        card_height: float,
        content_width: float,
        scale: float,
    ) -> None:
        chip_gap = max(4, int(DISPLAY_LAYOUT["current_group_gap"] * scale))
        chip_width = max(
            50, int(DISPLAY_LAYOUT["current_group_chip_width"] * scale)
        )
        more_width = max(
            52, int(DISPLAY_LAYOUT["current_group_more_width"] * scale)
        )
        slot_width = max(chip_width, more_width)
        horizontal_padding = max(8, int(16 * scale))
        columns = max(
            1,
            min(
                DISPLAY_LAYOUT["current_group_max_columns"],
                int(
                    (content_width - 2 * horizontal_padding + chip_gap)
                    / (slot_width + chip_gap)
                ),
            ),
        )
        max_rows = DISPLAY_LAYOUT["current_group_max_rows"]
        capacity = columns * max_rows
        has_more = len(customer_ids) > capacity
        visible_ids = customer_ids[: capacity - 1] if has_more else customer_ids
        items = [(customer_id, False) for customer_id in visible_ids]
        if has_more:
            items.append((f"+{len(customer_ids) - len(visible_ids)} more", True))

        chip_height = max(
            20, int(DISPLAY_LAYOUT["current_group_chip_height"] * scale)
        )
        row_count = (len(items) + columns - 1) // columns
        center_y = card_top + card_height * DISPLAY_LAYOUT["current_group_center_y"]
        for row_index in range(row_count):
            row_items = items[row_index * columns : (row_index + 1) * columns]
            row_widths = [
                more_width if is_more else chip_width for _, is_more in row_items
            ]
            total_width = sum(row_widths) + chip_gap * (len(row_widths) - 1)
            item_left = center_x - total_width / 2
            row_y = center_y + (
                row_index - (row_count - 1) / 2
            ) * (chip_height + chip_gap)
            for (label, is_more), item_width in zip(row_items, row_widths):
                self._rounded_rectangle(
                    item_left,
                    row_y - chip_height / 2,
                    item_left + item_width,
                    row_y + chip_height / 2,
                    radius=max(4, int(chip_height / 2)),
                    fill=(
                        DISPLAY_COLORS["gold"]
                        if is_more
                        else DISPLAY_COLORS["queue_chip"]
                    ),
                    outline="",
                    line_width=0,
                    tags=("content", "current-group"),
                )
                self._text(
                    item_left + item_width / 2,
                    row_y,
                    label,
                    max(
                        8,
                        int(
                            DISPLAY_FONT_SIZES[
                                "current_group_more"
                                if is_more
                                else "current_group_id"
                            ]
                            * scale
                        ),
                    ),
                    bold=True,
                    color=(
                        DISPLAY_COLORS["queue"]
                        if is_more
                        else DISPLAY_COLORS["white"]
                    ),
                    tags=("content", "current-group"),
                )
                item_left += item_width + chip_gap

    def _draw_stats(
        self,
        snapshot: QueueSnapshot,
        left: float,
        content_width: float,
        height: int,
        scale: float,
    ) -> None:
        colors = DISPLAY_COLORS
        top = height * DISPLAY_LAYOUT["stats_top"]
        tile_height = height * DISPLAY_LAYOUT["stats_height"]
        gap = max(6, int(16 * scale))
        tile_width = (content_width - 2 * gap) / 3
        waiting_count = len(snapshot.waiting)
        next_customer = snapshot.waiting[0].customer_id if snapshot.waiting else "—"
        average_wait = self._average_wait_minutes(snapshot)
        tiles = (
            ("NEXT IN LINE", next_customer, "Next customer", colors["mint"]),
            ("WAITING", str(waiting_count), "customers in queue", colors["sky"]),
            (
                "AVERAGE WAIT",
                f"{average_wait} min" if average_wait is not None else "—",
                "estimated time",
                colors["soft_lavender"],
            ),
        )
        for index, (heading, value, hint, accent) in enumerate(tiles):
            x1 = left + index * (tile_width + gap)
            x2 = x1 + tile_width
            self._rounded_rectangle(
                x1,
                top,
                x2,
                top + tile_height,
                radius=max(5, int(10 * scale)),
                fill=DISPLAY_COLORS["panel"],
                outline="",
                line_width=0,
                tags=("content",),
            )
            self._text(
                (x1 + x2) / 2,
                top + tile_height * DISPLAY_LAYOUT["stat_heading_y"],
                heading,
                max(8, int(DISPLAY_FONT_SIZES["stat_title"] * scale)),
                bold=True,
                color=accent,
                tags=("content",),
            )
            self._text(
                (x1 + x2) / 2,
                top + tile_height * DISPLAY_LAYOUT["stat_value_y"],
                value,
                max(9, int(DISPLAY_FONT_SIZES["stat_value"] * scale)),
                bold=True,
                color=accent,
                tags=("content",),
            )
            self._text(
                (x1 + x2) / 2,
                top + tile_height * DISPLAY_LAYOUT["stat_hint_y"],
                hint,
                max(8, int(DISPLAY_FONT_SIZES["stat_hint"] * scale)),
                color=DISPLAY_COLORS["white"],
                tags=("content",),
            )

    def _draw_recent(
        self,
        snapshot: QueueSnapshot,
        left: float,
        content_width: float,
        height: int,
        scale: float,
    ) -> None:
        recent = sorted(
            (stall for stall in snapshot.stalls if stall.customer_id),
            key=lambda stall: (stall.last_called_at or "", stall.stall_id),
            reverse=True,
        )[:5]
        center = left + content_width / 2
        title_y = height * DISPLAY_LAYOUT["recent_title_y"]
        self._text(
            center,
            title_y,
            "RECENTLY CALLED",
            max(9, int(DISPLAY_FONT_SIZES["recent_title"] * scale)),
            bold=True,
            color=DISPLAY_COLORS["white"],
            tags=("content",),
        )
        ids = [
            (
                f"{stall.customer_ids[0]} +{len(stall.customer_ids) - 1}"
                if len(stall.customer_ids) > 1
                else stall.customer_id
            )
            for stall in recent
        ] or ["No recent calls"]
        pill_gap = max(5, int(10 * scale))
        target_pill_width = max(36, int(DISPLAY_LAYOUT["recent_pill_width"] * scale))
        visible_pill_count = max(
            1,
            int((content_width + pill_gap) / (target_pill_width + pill_gap)),
        )
        ids = ids[:visible_pill_count]
        pill_width = min(
            target_pill_width,
            (content_width - pill_gap * (len(ids) - 1)) / len(ids),
        )
        pill_height = max(
            20, int(DISPLAY_LAYOUT["recent_pill_height"] * scale)
        )
        total_width = len(ids) * pill_width + (len(ids) - 1) * pill_gap
        start = center - total_width / 2
        pill_y = height * DISPLAY_LAYOUT["recent_pills_y"]
        for index, customer_id in enumerate(ids):
            x1 = start + index * (pill_width + pill_gap)
            self._rounded_rectangle(
                x1,
                pill_y - pill_height / 2,
                x1 + pill_width,
                pill_y + pill_height / 2,
                radius=max(4, int(6 * scale)),
                fill=DISPLAY_COLORS["panel"],
                outline="",
                line_width=0,
                tags=("content",),
            )
            self._text(
                x1 + pill_width / 2,
                pill_y,
                customer_id,
                max(8, int(DISPLAY_FONT_SIZES["recent_id"] * scale)),
                bold=True,
                color=DISPLAY_COLORS["white"],
                tags=("content",),
            )

    def _draw_waiting_queue(
        self,
        snapshot: QueueSnapshot,
        left: float,
        content_width: float,
        height: int,
        scale: float,
    ) -> None:
        top = height * DISPLAY_LAYOUT["queue_top"]
        queue_height = height * DISPLAY_LAYOUT["queue_height"]
        self._rounded_rectangle(
            left,
            top,
            left + content_width,
            top + queue_height,
            radius=max(5, int(8 * scale)),
            fill=DISPLAY_COLORS["queue"],
            outline="",
            line_width=0,
            tags=("content",),
        )
        self._text(
            left + content_width / 2,
            top + queue_height * DISPLAY_LAYOUT["queue_total_y"],
            f"TOTAL IN LINE: {len(snapshot.waiting)}",
            max(10, int(DISPLAY_FONT_SIZES["queue_total"] * scale)),
            bold=True,
            color=DISPLAY_COLORS["gold"],
            width=max(20, content_width - 24),
            tags=("content",),
        )
        waiting_ids = [record.customer_id for record in snapshot.waiting]
        chip_gap = max(3, int(DISPLAY_LAYOUT["queue_chip_gap"] * scale))
        chip_width = max(40, int(DISPLAY_LAYOUT["queue_chip_width"] * scale))
        more_width = max(48, int(DISPLAY_LAYOUT["queue_more_width"] * scale))
        slot_width = max(chip_width, more_width)
        horizontal_padding = int(
            DISPLAY_LAYOUT["queue_horizontal_padding"] * scale
        )
        row_capacity = max(
            1,
            int(
                (content_width - 2 * horizontal_padding + chip_gap)
                / (slot_width + chip_gap)
            ),
        )
        max_slots = row_capacity * 2
        has_more = len(waiting_ids) > max_slots
        visible_ids = waiting_ids[: max_slots - 1] if has_more else waiting_ids
        items = [(customer_id, False) for customer_id in visible_ids]
        if has_more:
            items.append((f"+{len(waiting_ids) - len(visible_ids)} more", True))

        chip_height = max(
            16, int(DISPLAY_LAYOUT["queue_chip_height"] * scale)
        )
        rows = (items[:row_capacity], items[row_capacity:])
        row_positions = (
            DISPLAY_LAYOUT["queue_first_row_y"],
            DISPLAY_LAYOUT["queue_second_row_y"],
        )
        for row_index, row_items in enumerate(rows):
            if not row_items:
                continue
            widths = [
                more_width if is_more else chip_width
                for _, is_more in row_items
            ]
            row_width = sum(widths) + chip_gap * (len(widths) - 1)
            item_left = left + (content_width - row_width) / 2
            center_y = top + queue_height * row_positions[row_index]
            for (label, is_more), item_width in zip(row_items, widths):
                self._rounded_rectangle(
                    item_left,
                    center_y - chip_height / 2,
                    item_left + item_width,
                    center_y + chip_height / 2,
                    radius=max(4, int(chip_height / 2)),
                    fill=(
                        DISPLAY_COLORS["gold"]
                        if is_more
                        else DISPLAY_COLORS["queue_chip"]
                    ),
                    outline="",
                    line_width=0,
                    tags=("content",),
                )
                self._text(
                    item_left + item_width / 2,
                    center_y,
                    label,
                    max(
                        8,
                        int(
                            DISPLAY_FONT_SIZES[
                                "queue_more" if is_more else "queue_id"
                            ]
                            * scale
                        ),
                    ),
                    bold=True,
                    color=(
                        DISPLAY_COLORS["queue"]
                        if is_more
                        else DISPLAY_COLORS["white"]
                    ),
                    tags=("content",),
                )
                item_left += item_width + chip_gap

    def _draw_footer(self, width: int, height: int, scale: float) -> None:
        y = height * DISPLAY_LAYOUT["footer_y"]
        date_font = max(8, int(DISPLAY_FONT_SIZES["footer_date"] * scale))
        clock_font = max(9, int(DISPLAY_FONT_SIZES["footer_clock"] * scale))
        self._date_item = self._text(
            width * 0.25,
            y,
            "",
            date_font,
            bold=True,
            color=DISPLAY_COLORS["white"],
            tags=("content", "date"),
        )
        self._clock_item = self._text(
            width * 0.50,
            y,
            "",
            clock_font,
            bold=True,
            color=DISPLAY_COLORS["gold"],
            tags=("content", "clock"),
        )
        self._text(
            width * 0.75,
            y,
            "Thank you for waiting",
            date_font,
            bold=True,
            color=DISPLAY_COLORS["white"],
            tags=("content",),
        )
        self._update_clock_text()

    def _update_clock_text(self) -> None:
        now = datetime.now().astimezone()
        if self._date_item is not None:
            self.canvas.itemconfigure(
                self._date_item, text=now.strftime("%A, %B %d, %Y")
            )
        if self._clock_item is not None:
            self.canvas.itemconfigure(self._clock_item, text=now.strftime("%I:%M:%S %p"))

    def _tick_clock(self) -> None:
        if not self.winfo_exists():
            return
        self._update_clock_text()
        self._clock_after = self.after(1_000, self._tick_clock)

    def _average_wait_minutes(self, snapshot: QueueSnapshot) -> int | None:
        if not snapshot.waiting:
            return None
        now = datetime.now(timezone.utc)
        durations = []
        for record in snapshot.waiting:
            try:
                added = datetime.fromisoformat(record.added_at)
                if added.tzinfo is None:
                    added = added.replace(tzinfo=timezone.utc)
                durations.append(max(0, (now - added).total_seconds() / 60))
            except ValueError:
                continue
        if not durations:
            return None
        return round(sum(durations) / len(durations))

    def _layout_scale(self, width: int, height: int) -> float:
        return self._viewport_scale(width, height) * self.scale

    def _viewport_scale(self, width: int, height: int) -> float:
        return min(
            width / DISPLAY_LAYOUT["reference_width"],
            height / DISPLAY_LAYOUT["reference_height"],
        )

    def _text(
        self,
        x: float,
        y: float,
        text: str,
        size: int,
        bold: bool = False,
        color: str | None = None,
        anchor: str = "center",
        width: float | None = None,
        tags: tuple[str, ...] = ("content",),
    ) -> int:
        options = {
            "text": text,
            "font": (FONT_FAMILY, size, "bold" if bold else "normal"),
            "fill": color or DISPLAY_COLORS["white"],
            "anchor": anchor,
            "tags": tags,
        }
        if width is not None:
            options["width"] = width
        return self.canvas.create_text(x, y, **options)

    def _rounded_rectangle(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        radius: int,
        fill: str,
        outline: str,
        line_width: int,
        tags: tuple[str, ...],
    ) -> int:
        points = (
            x1 + radius, y1, x2 - radius, y1,
            x2, y1, x2, y1 + radius,
            x2, y2 - radius, x2, y2,
            x2 - radius, y2, x1 + radius, y2,
            x1, y2, x1, y2 - radius,
            x1, y1 + radius, x1, y1,
        )
        return self.canvas.create_polygon(
            points,
            smooth=True,
            splinesteps=12,
            fill=fill,
            outline=outline,
            width=line_width,
            tags=tags,
        )

    def _hex_color(self, color: str) -> tuple[int, int, int]:
        return tuple(int(color[index : index + 2], 16) for index in (1, 3, 5))

    def _on_destroy(self, event: Any) -> None:
        if event.widget is not self:
            return
        if self._resize_after is not None:
            self.after_cancel(self._resize_after)
            self._resize_after = None
        if self._clock_after is not None:
            self.after_cancel(self._clock_after)
            self._clock_after = None


class DisplayWindow:
    """Manage a standalone or secondary-monitor queue display."""

    def __init__(
        self,
        parent: Any,
        service: QueueService,
        use_parent: bool = False,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        """Create the display, subscribe to service updates, and start polling."""
        self.service = service
        self.window = parent if use_parent else ctk.CTkToplevel(parent)
        self.on_close = on_close
        self._events: queue.Queue[QueueSnapshot] = queue.Queue(maxsize=1)
        self._closed = False
        self._last_announcement: tuple[int, str] | None = None
        self.window.title("Queue Display Board")
        self.window.geometry(f"{WINDOW_DISPLAY_WIDTH}x{WINDOW_DISPLAY_HEIGHT}")
        self.window.configure(fg_color=COLORS["white"])
        self.window.grid_rowconfigure(0, weight=1)
        self.window.grid_columnconfigure(0, weight=1)
        self.board = DisplayBoard(self.window)
        self.board.grid(row=0, column=0, sticky="nsew")
        self.window.bind("<F11>", self._toggle_fullscreen)
        self.window.bind("<Escape>", self._exit_fullscreen)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._unsubscribe = self.service.subscribe(self._receive_snapshot)
        self.refresh(self.service.get_snapshot(), announce=False)
        self.window.after(DISPLAY_EVENT_POLL_MS, self._drain_events)
        self.window.after(DISPLAY_POLL_MS, self._poll_database)

    def refresh(self, snapshot: QueueSnapshot, announce: bool = True) -> None:
        """Apply a snapshot and announce a newly called customer if enabled."""
        if self._closed:
            return
        self.board.refresh(snapshot)
        stall = next(
            (item for item in snapshot.stalls if item.stall_id == snapshot.highlighted_stall),
            None,
        )
        customer_ids = (
            stall.customer_ids or ((stall.customer_id,) if stall.customer_id else ())
            if stall is not None
            else ()
        )
        if stall is None or not customer_ids or not stall.last_called_at:
            self._last_announcement = None
            return
        call_key = (stall.stall_id, stall.last_called_at)
        should_announce = announce and self._last_announcement != call_key
        self._last_announcement = call_key
        if should_announce and snapshot.sound_enabled:
            self._announce(stall.stall_id, ", ".join(customer_ids))

    def close(self) -> None:
        """Stop background refreshes and close the display window."""
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        if self.on_close is not None:
            self.on_close()
        self.window.destroy()

    def _receive_snapshot(self, snapshot: QueueSnapshot) -> None:
        try:
            self._events.put_nowait(snapshot)
        except queue.Full:
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            self._events.put_nowait(snapshot)

    def _drain_events(self) -> None:
        if self._closed:
            return
        newest = None
        while True:
            try:
                newest = self._events.get_nowait()
            except queue.Empty:
                break
        if newest is not None:
            self.refresh(newest)
        self.window.after(DISPLAY_EVENT_POLL_MS, self._drain_events)

    def _poll_database(self) -> None:
        if self._closed:
            return
        try:
            self.refresh(self.service.get_snapshot())
        except sqlite3.Error:
            LOGGER.exception("Could not refresh the display from the queue database.")
        self.window.after(DISPLAY_POLL_MS, self._poll_database)

    def _toggle_fullscreen(self, _event=None) -> str:
        current = bool(self.window.attributes("-fullscreen"))
        self.window.attributes("-fullscreen", not current)
        return "break"

    def _exit_fullscreen(self, _event=None) -> str:
        self.window.attributes("-fullscreen", False)
        return "break"

    def _announce(self, stall_id: int, customer_id: str) -> None:
        message = f"Customer{'' if ',' not in customer_id else 's'} {customer_id}, please proceed to Stall {stall_id}"

        def speak() -> None:
            """Play a chime and speak the call when optional audio is available."""
            try:
                import winsound

                winsound.MessageBeep(winsound.MB_OK)
            except ImportError:
                pass
            except (OSError, RuntimeError) as error:
                LOGGER.warning("Could not play the queue chime: %s", error)
            try:
                import pyttsx3

                engine = pyttsx3.init()
                engine.say(message)
                engine.runAndWait()
            except ImportError:
                return
            except (OSError, RuntimeError) as error:
                LOGGER.warning("Could not speak the queue announcement: %s", error)

        threading.Thread(target=speak, daemon=True).start()
