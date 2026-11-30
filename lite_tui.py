"""Lite TUI: a small, cross-platform terminal system monitor."""

from __future__ import annotations

from collections import deque
from datetime import datetime
from typing import Iterable

import psutil
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static


SPARK_CHARS = "▁▂▃▄▅▆▇█"
HISTORY_SIZE = 48


def sparkline(values: Iterable[float], *, ceiling: float = 100.0) -> str:
    """Render recent numeric samples as a compact Unicode sparkline."""
    samples = list(values)
    if not samples:
        return "—"
    maximum = max(ceiling, max(samples))
    if maximum <= 0:
        return SPARK_CHARS[0] * len(samples)
    return "".join(SPARK_CHARS[min(7, int(max(0, value) / maximum * 7))] for value in samples)


def format_bytes(value: float) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"


def read_temperature() -> float | None:
    """Return the first available hardware temperature, if supported."""
    try:
        sensors = psutil.sensors_temperatures(fahrenheit=False)
    except (AttributeError, OSError):
        return None
    for readings in sensors.values():
        for reading in readings:
            if reading.current is not None:
                return float(reading.current)
    return None


class KillConfirm(Screen[bool]):
    """Small confirmation screen; never signal a process without consent."""

    BINDINGS = [Binding("y", "confirm", "Confirm"), Binding("n,escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    KillConfirm { align: center middle; background: $background 80%; }
    #confirm-box { width: 64; height: auto; padding: 1 2; border: round $warning; background: $surface; }
    #confirm-title { text-style: bold; color: $warning; }
    """

    def __init__(self, pid: int, name: str) -> None:
        super().__init__()
        self.pid = pid
        self.process_name = name

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static("Confirm process termination", id="confirm-title")
            yield Static(f"Send terminate signal to {self.process_name} (PID {self.pid})?\n\n[y] Yes    [n] No")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class LiteTUI(App[None]):
    """Minimal live system monitor with a confirmation-protected process action."""

    TITLE = "Lite TUI"
    SUB_TITLE = "Minimal system monitor"
    CSS = """
    Screen { background: #101318; }
    #metrics { height: 3; margin: 0 1; padding: 0 1; border: round #454b54; }
    #graphs { height: 5; margin: 0 1; padding: 0 1; border: round #454b54; color: #78dce8; }
    #network { height: 3; margin: 0 1; padding: 0 1; border: round #454b54; }
    #processes { height: 1fr; margin: 0 1; border: round #454b54; }
    DataTable { background: #101318; }
    Footer { background: #1b2028; }
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("s", "sort", "Sort CPU/RAM"),
        Binding("k", "kill_selected", "Terminate selected"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.cpu_history: deque[float] = deque(maxlen=HISTORY_SIZE)
        self.ram_history: deque[float] = deque(maxlen=HISTORY_SIZE)
        self.temp_history: deque[float] = deque(maxlen=HISTORY_SIZE)
        self.sort_by = "cpu"
        self.previous_net = psutil.net_io_counters()
        self.last_processes: dict[int, tuple[str, float, float]] = {}

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("Starting monitor…", id="metrics")
        yield Static("", id="graphs")
        yield Static("", id="network")
        table = DataTable(id="processes", zebra_stripes=True)
        table.cursor_type = "row"
        yield table
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#processes", DataTable)
        table.add_columns("PID", "PROCESS", "CPU %", "MEM %")
        psutil.cpu_percent(interval=None)  # prime the CPU sampler
        self.refresh_metrics()
        self.set_interval(1.0, self.refresh_metrics)

    def refresh_metrics(self) -> None:
        cpu = psutil.cpu_percent(interval=None)
        memory = psutil.virtual_memory()
        temperature = read_temperature()
        self.cpu_history.append(cpu)
        self.ram_history.append(memory.percent)
        if temperature is not None:
            self.temp_history.append(temperature)

        temp_label = f"{temperature:.1f}°C" if temperature is not None else "N/A"
        self.query_one("#metrics", Static).update(
            f"CPU  {cpu:5.1f}%   RAM  {format_bytes(memory.used)} / {format_bytes(memory.total)} ({memory.percent:.1f}%)   TEMP  {temp_label}   {datetime.now().strftime('%H:%M:%S')}"
        )
        temp_graph = sparkline(self.temp_history, ceiling=100) if self.temp_history else "N/A"
        self.query_one("#graphs", Static).update(
            Text.from_markup(
                f"CPU  {sparkline(self.cpu_history)}\nRAM  {sparkline(self.ram_history)}\nTEMP {temp_graph}"
            )
        )

        current_net = psutil.net_io_counters()
        sent_rate = max(0, current_net.bytes_sent - self.previous_net.bytes_sent)
        recv_rate = max(0, current_net.bytes_recv - self.previous_net.bytes_recv)
        self.previous_net = current_net
        self.query_one("#network", Static).update(
            f"NETWORK   ↓ {format_bytes(recv_rate)}/s   ↑ {format_bytes(sent_rate)}/s   (since previous update)"
        )
        self.refresh_processes()

    def refresh_processes(self) -> None:
        processes: list[tuple[int, str, float, float]] = []
        for process in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                info = process.info
                pid = int(info["pid"])
                name = str(info.get("name") or "?")
                cpu = float(info.get("cpu_percent") or 0.0)
                memory = float(info.get("memory_percent") or 0.0)
                processes.append((pid, name, cpu, memory))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, TypeError, ValueError):
                continue

        sort_index = 2 if self.sort_by == "cpu" else 3
        top_processes = sorted(processes, key=lambda item: item[sort_index], reverse=True)[:5]
        table = self.query_one("#processes", DataTable)
        selected_pid: int | None = None
        if table.row_count:
            try:
                selected_pid = int(table.get_row_at(table.cursor_row)[0])
            except (IndexError, TypeError, ValueError):
                pass
        table.clear()
        self.last_processes = {pid: (name, cpu, memory) for pid, name, cpu, memory in top_processes}
        for pid, name, cpu, memory in top_processes:
            table.add_row(str(pid), name[:40], f"{cpu:5.1f}", f"{memory:5.1f}", key=str(pid))
        if top_processes and selected_pid is not None:
            for row, item in enumerate(top_processes):
                if item[0] == selected_pid:
                    table.move_cursor(row=row, animate=False)
                    break
        table.border_title = f"TOP 5 PROCESSES — sort: {self.sort_by.upper()} (press S to switch)"

    def action_sort(self) -> None:
        self.sort_by = "memory" if self.sort_by == "cpu" else "cpu"
        self.refresh_processes()

    def action_kill_selected(self) -> None:
        table = self.query_one("#processes", DataTable)
        if not table.row_count:
            self.notify("No process is selected.", severity="warning")
            return
        try:
            pid = int(table.get_row_at(table.cursor_row)[0])
        except (IndexError, TypeError, ValueError):
            self.notify("Select a process first.", severity="warning")
            return
        if pid == psutil.Process().pid or pid <= 1:
            self.notify("This process is protected.", severity="error")
            return
        name = self.last_processes.get(pid, ("unknown", 0.0, 0.0))[0]
        self.push_screen(KillConfirm(pid, name), lambda confirmed: self.terminate_process(pid) if confirmed else None)

    def terminate_process(self, pid: int) -> None:
        try:
            process = psutil.Process(pid)
            process.terminate()
            self.notify(f"Terminate signal sent to PID {pid}.", severity="information")
        except psutil.NoSuchProcess:
            self.notify(f"PID {pid} has already exited.", severity="warning")
        except psutil.AccessDenied:
            self.notify(f"Permission denied: could not terminate PID {pid}.", severity="error")


def main() -> None:
    LiteTUI().run()


if __name__ == "__main__":
    main()
