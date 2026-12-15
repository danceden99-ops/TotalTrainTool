"""Locos page: DCS52 slot table (with roster names/thumbnails) and a consist tree."""
import json
from typing import Dict, List

from nicegui import ui

from .common import Selection


def _fmt_funcs(entry, fstr: str) -> str:
    if not fstr or entry is None:
        return fstr
    out = []
    for tok in fstr.split():
        try:
            n = int(tok[1:])
        except ValueError:
            out.append(tok)
            continue
        label = entry.label_for(n)
        out.append(f"{tok} {label}" if label else tok)
    return ", ".join(out)


def slot_rows(app, shell) -> List[dict]:
    roster = app.roster
    wifi_slots = app.engine.inferred_consist_slots()
    rows = []
    for s in app.decoder.slots.values():
        entry = roster.lookup(s.address) if (s.address > 0 and roster.count) else None
        mism = app.engine.mismatch.get(s.address, "") if s.address else ""
        selected = shell.selection.kind == "loco" and s.address > 0 and shell.selection.value == s.address
        if entry:
            disp_name = entry.display_name
        elif s.status != "Free" and s.address == 0:
            disp_name = "Analog / DC (Loco 0)" if s.address_known else "(addr unknown)"
        else:
            disp_name = ""
        addr_val = s.address if s.address > 0 else (0 if (s.status != "Free" and s.address_known) else ("?" if s.status != "Free" else ""))
        rows.append({
            "slot": s.slot,
            "thumb": f"/roster_img/{s.address}" if (entry and entry.image_path) else "",
            "name": ("> " if selected else "") + disp_name,
            "address": addr_val,
            "status": s.status,
            "consist": "WiFi Consist" if (s.consist == "None" and s.slot in wifi_slots) else s.consist,
            "speed_steps": s.speed_steps,
            "direction": s.direction, "speed": s.speed,
            "functions": _fmt_funcs(entry, s.functions),
            "check": ("WARN " + mism) if mism else "",
            "last_seen": s.last_seen,
        })
    return rows


def consist_nodes(app) -> List[dict]:
    """Build a tree from observed LINK/UNLINK messages plus slot status bits."""
    d = app.decoder
    parent: Dict[int, int] = dict(d.consist_parent)
    children: Dict[int, List[int]] = {}
    for slave, master in parent.items():
        children.setdefault(master, []).append(slave)

    def label(slot: int) -> str:
        s = d.slots.get(slot)
        if s is None or s.address <= 0:
            return f"Slot {slot}"
        name = app.name_for(str(s.address))
        who = f"{name} (#{s.address})" if name else f"Loco {s.address}"
        return f"Slot {slot}: {who} - {s.consist}, speed {s.speed} {s.direction}"

    seen = set()

    def node(slot: int) -> dict:
        seen.add(slot)
        kids = [node(c) for c in sorted(children.get(slot, [])) if c not in seen]
        n = {"id": f"s{slot}", "label": label(slot)}
        if kids:
            n["children"] = kids
        return n

    roots = sorted({m for m in children if m not in parent} |
                   {s.slot for s in d.slots.values() if s.consist == "TOP (MU)" and s.address > 0})
    nodes = [node(r) for r in roots if r not in seen]
    orphans = [s.slot for s in d.slots.values()
               if s.consist in ("Sub-Member", "Mid-Consist") and s.address > 0 and s.slot not in seen]
    if orphans:
        nodes.append({
            "id": "orphans", "label": "Members with unknown parent (consist formed before capture started)",
            "children": [{"id": f"s{o}", "label": label(o)} for o in orphans],
        })
    for grp in app.engine.inferred_consists():
        nodes.append({
            "id": f"wifi_{'_'.join(str(s) for s in grp)}",
            "label": f"WiFi / App Consist ({len(grp)} locos — inferred from synchronized speed commands)",
            "children": [{"id": f"w{s}", "label": label(s)} for s in grp],
        })
    return nodes


def _hc(col: dict) -> dict:
    """Mark a table column as hidden in the compact (phone/tablet) layout."""
    return {**col, "classes": "tt-hide-compact", "headerClasses": "tt-hide-compact"}


def build(app, shell):
    with ui.column().classes("w-full gap-2"):
        toggle = ui.toggle(["Slots", "Consists"], value="Slots")

        slots_box = ui.column().classes("w-full gap-2")
        with slots_box:
            ui.label("DCS52 Zephyr Express 20-Slot Live State").classes("text-base font-semibold")
            ui.label("Click a row to focus that locomotive in the Stream and Layout views.").classes("text-xs text-slate-400")
            table = ui.table(
                columns=[
                    {"name": "slot", "label": "Slot", "field": "slot", "align": "left"},
                    _hc({"name": "thumb", "label": "", "field": "thumb", "align": "left"}),
                    {"name": "name", "label": "Name", "field": "name", "align": "left"},
                    {"name": "address", "label": "Addr", "field": "address", "align": "left"},
                    {"name": "status", "label": "Status", "field": "status", "align": "left"},
                    {"name": "consist", "label": "MU / Consist", "field": "consist", "align": "left"},
                    _hc({"name": "speed_steps", "label": "Steps", "field": "speed_steps", "align": "left"}),
                    {"name": "direction", "label": "Dir", "field": "direction", "align": "left"},
                    {"name": "speed", "label": "Speed", "field": "speed", "align": "left"},
                    _hc({"name": "functions", "label": "Functions", "field": "functions", "align": "left"}),
                    {"name": "check", "label": "Roster check", "field": "check", "align": "left"},
                    _hc({"name": "last_seen", "label": "Last Seen", "field": "last_seen", "align": "left"}),
                ],
                rows=[], row_key="slot",
            ).props("dense flat").classes("w-full font-mono text-xs")
            table.add_slot(
                "body-cell-thumb",
                '<q-td :props="props"><img v-if="props.value" :src="props.value" '
                'style="height:28px;border-radius:4px"/></q-td>',
            )

            def on_row(e) -> None:
                try:
                    row = e.args[1]
                    if row.get("address"):
                        shell.select(Selection("loco", int(row["address"])))
                except (IndexError, KeyError, TypeError, ValueError):
                    pass

            table.on("rowClick", on_row)

        cons_box = ui.column().classes("w-full gap-2")
        with cons_box:
            ui.label("Consists (MU)").classes("text-base font-semibold")
            ui.label(
                "Built from observed LINK / UNLINK messages and slot status bits. Consists created before "
                "capture started show their members without a known parent."
            ).classes("text-xs text-slate-400")
            tree = ui.tree([], node_key="id", label_key="label").classes("w-full")
            tree_empty = ui.label("No consists observed.").classes("text-xs text-slate-500")
        cons_box.set_visibility(False)

        def apply_view() -> None:
            slots_box.set_visibility(toggle.value == "Slots")
            cons_box.set_visibility(toggle.value == "Consists")

        toggle.on_value_change(lambda _: apply_view())

    tree_key = [""]

    def refresh() -> None:
        if toggle.value == "Slots":
            table.rows = slot_rows(app, shell)
            table.update()
        else:
            nodes = consist_nodes(app)
            key = json.dumps(nodes, sort_keys=True)
            if key != tree_key[0]:
                tree_key[0] = key
                tree._props["nodes"] = nodes
                tree.update()
                tree.expand()
            tree_empty.set_visibility(not nodes)

    return refresh
