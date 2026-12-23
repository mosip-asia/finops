"""A4 PN Settlement PDF report generator with red-highlighted bank rows."""

from __future__ import annotations

import datetime as dt
import pathlib
from collections import defaultdict
from typing import Any

import click
import pymupdf

from finops.config import Settings, Workspace, load_drive_state, require_registry
from finops.parsers import detect_pdf_provider
from finops.reconcile import build_receipt_index, run_reconciliation

NAVY = (27 / 255, 54 / 255, 93 / 255)  # #1B365D
RED = (220 / 255, 38 / 255, 38 / 255)  # #DC2626
LINK_BLUE = (29 / 255, 78 / 255, 216 / 255)  # #1D4ED8
TEXT_DARK = (34 / 255, 34 / 255, 34 / 255)
TEXT_MUTED = (100 / 255, 116 / 255, 139 / 255)


def _resolve_statement_drive_url(drive_state: dict[str, Any], fname: str) -> str:
    """Resolve a statement or card-proof filename to its Google Drive URL, if synced."""
    files_map = drive_state.get("files", {})
    for candidate in (f"statements/{fname}", f"statements/card-proofs/{fname}", fname):
        info = files_map.get(candidate)
        if isinstance(info, dict) and info.get("url"):
            return str(info["url"])
    return ""


def render_annotated_kbank_page(
    kbank_pdf: pathlib.Path,
    page_idx: int,
    bboxes: list[list[float]],
    dpi: int = 180,
) -> bytes:
    """Draw 2pt red highlight boxes around matched statement rows and return PNG bytes."""
    doc = pymupdf.open(kbank_pdf)
    page = doc[page_idx]
    for bb in bboxes:
        rect = pymupdf.Rect(bb[0], bb[1], bb[2], bb[3])
        shape = page.new_shape()
        shape.draw_rect(rect)
        shape.finish(color=RED, width=2.0)
        shape.commit()
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    data = pix.tobytes("png")
    doc.close()
    return data


def add_header_bar(
    page: pymupdf.Page,
    title: str,
    subtitle: str,
    drive_url: str = "",
) -> None:
    pw = page.rect.width
    bar = pymupdf.Rect(0, 0, pw, 56)
    page.draw_rect(bar, color=None, fill=NAVY)
    page.insert_text(
        (36, 25), title.replace("—", "-"), fontsize=11.5, fontname="hebo", color=(1, 1, 1)
    )
    sub_fs = 7.2 if len(subtitle) > 105 else 8.2
    page.insert_text(
        (36, 43),
        subtitle.replace("—", "-"),
        fontsize=sub_fs,
        fontname="helv",
        color=(0.86, 0.90, 0.96),
    )
    if drive_url:
        link_rect = pymupdf.Rect(pw - 114.0, 13.0, pw - 32.0, 30.0)
        page.insert_textbox(
            link_rect,
            "[Open on Drive]",
            fontsize=7.8,
            fontname="hebo",
            color=(0.75, 0.87, 1.0),
            align=pymupdf.TEXT_ALIGN_RIGHT,
        )
        page.insert_link({"kind": pymupdf.LINK_URI, "from": link_rect, "uri": drive_url})


def build_settlement_report(
    ws: Workspace,
    settings: Settings,
    month: str,
    grant: str,
) -> pathlib.Path:
    """Generate data/pn/settlements/<YYYY-MM>-<GRANT>-Settlement.pdf with clickable Drive links."""
    recon = run_reconciliation(ws, settings)
    registry = require_registry(ws, settings)
    drive_state = load_drive_state(ws)
    receipt_index = build_receipt_index(ws)
    curr = settings.currency

    items = [r for r in recon["records"] if r["month"] == month and r["grant"] == grant]
    if not items:
        raise SystemExit(f"No invoice records found for month={month}, grant={grant}")

    month_label = dt.date.fromisoformat(f"{month}-01").strftime("%B %Y")
    ws.pn_settlements_dir.mkdir(parents=True, exist_ok=True)
    out_pdf = ws.pn_settlements_dir / f"{month}-{grant}-Settlement.pdf"

    out_doc = pymupdf.open()
    a4_w, a4_h = 595.28, 841.89

    # ---- Page 1: Summary Sheet ----
    p1 = out_doc.new_page(width=a4_w, height=a4_h)
    add_header_bar(
        p1,
        f"{settings.report_title} — {month_label}",
        f"Grant: {grant}  |  Generated: {dt.date.today().isoformat()}  |  Currency: {curr}",
    )

    margin = 36.0
    y = 84.0
    col_x = [margin, 136.0, 198.0, 366.0, 488.0, a4_w - margin]

    def draw_table_row(
        vals: list[str],
        y_pos: float,
        h: float = 22.0,
        bg: tuple[float, float, float] | None = None,
        bold: bool = False,
        color: tuple[float, float, float] = TEXT_DARK,
        fs: float = 8.5,
        right_last: bool = True,
        cell_links: dict[int, str] | None = None,
    ) -> None:
        rect = pymupdf.Rect(margin, y_pos, a4_w - margin, y_pos + h)
        p1.draw_rect(rect, color=(0.82, 0.84, 0.87), fill=bg, width=0.5)
        fn = "hebo" if bold else "helv"
        for idx, text in enumerate(vals):
            x0, x1 = col_x[idx], col_x[idx + 1]
            if idx > 0:
                p1.draw_line((x0, y_pos), (x0, y_pos + h), color=(0.82, 0.84, 0.87), width=0.4)
            align = (
                pymupdf.TEXT_ALIGN_RIGHT if (idx == 4 and right_last) else pymupdf.TEXT_ALIGN_LEFT
            )
            box = pymupdf.Rect(x0 + 5.0, y_pos + 4.0, x1 - 5.0, y_pos + h - 2.0)
            url = (cell_links or {}).get(idx, "")
            cell_color = LINK_BLUE if (url and not bold) else color
            p1.insert_textbox(
                box, text.replace("—", "-"), fontsize=fs, fontname=fn, color=cell_color, align=align
            )
            if url:
                p1.insert_link({"kind": pymupdf.LINK_URI, "from": box, "uri": url})

    draw_table_row(
        ["Item / Project", "Date", "Invoice Filename", "Bank Ref(s)", f"Total ({curr})"],
        y,
        h=24.0,
        bg=NAVY,
        bold=True,
        color=(1, 1, 1),
        fs=8.5,
    )
    y += 24.0

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        grouped[str(it["budget_line"])].append(it)

    grand_total = 0.0
    unmatched_items: list[dict[str, Any]] = []
    used_statements: dict[str, str] = {}
    has_receipt_links = False
    for bl in sorted(grouped.keys()):
        p1.draw_rect(
            pymupdf.Rect(margin, y, a4_w - margin, y + 21.0),
            color=(0.82, 0.84, 0.87),
            fill=(0.91, 0.93, 0.96),
            width=0.5,
        )
        p1.insert_text((margin + 6.0, y + 14.0), bl, fontsize=9.0, fontname="hebo", color=NAVY)
        y += 21.0

        sub = 0.0
        for it in grouped[bl]:
            sub += float(it["paid_thb"])
            d_lbl = dt.date.fromisoformat(str(it["invoice_date"])).strftime("%d %b %Y")
            refs_list = [x.strip() for x in str(it["kbank_refs"]).split(",") if x.strip()]
            if not refs_list:
                ref_lbl = "Pending stmt"
                unmatched_items.append(it)
                row_h = 26.0
            elif len(refs_list) > 2:
                ref_lbl = ", ".join(refs_list[:2]) + ",\n" + ", ".join(refs_list[2:])
                row_h = 30.0
            else:
                ref_lbl = ", ".join(refs_list)
                row_h = 26.0

            item_stmts: list[str] = []
            for t in it.get("matched_txns", []):
                sname = str(t.get("statement_file") or "")
                if sname and sname not in item_stmts:
                    item_stmts.append(sname)
                    used_statements.setdefault(
                        sname, _resolve_statement_drive_url(drive_state, sname)
                    )
            cell_links: dict[int, str] = {}
            rec_url = str(it.get("drive_url") or "")
            if rec_url:
                cell_links[2] = rec_url
                has_receipt_links = True
            stmt_url = ""
            for sname in item_stmts:
                if used_statements.get(sname):
                    stmt_url = used_statements[sname]
                    break
            if not stmt_url:
                for pf in it.get("proof_files", []):
                    pf_name = str(pf or "")
                    pf_url = _resolve_statement_drive_url(drive_state, pf_name) if pf_name else ""
                    if pf_url:
                        used_statements.setdefault(pf_name, pf_url)
                        stmt_url = pf_url
                        break
            if stmt_url:
                cell_links[3] = stmt_url

            draw_table_row(
                [
                    str(it["project"]),
                    d_lbl,
                    str(it["invoice_file"]),
                    ref_lbl,
                    f"{float(it['paid_thb']):,.2f}",
                ],
                y,
                h=row_h,
                fs=7.6,
                cell_links=cell_links,
            )
            y += row_h
        grand_total += sub
        draw_table_row(
            ["", "", "", f"Subtotal - {bl.split(':', 1)[0]}", f"{sub:,.2f}"],
            y,
            h=21.0,
            bg=(0.97, 0.98, 0.99),
            bold=True,
            color=NAVY,
            fs=8.0,
        )
        y += 21.0

    draw_table_row(
        ["", "", "", f"GRAND TOTAL ({curr})", f"{grand_total:,.2f}"],
        y + 4.0,
        h=26.0,
        bg=NAVY,
        bold=True,
        color=(1, 1, 1),
        fs=9.0,
    )
    y += 46.0

    linked_stmts = [(name, url) for name, url in used_statements.items() if url]
    if linked_stmts:
        p1.insert_text(
            (margin, y),
            "Source Bank Statements (Google Drive):",
            fontsize=8.0,
            fontname="hebo",
            color=NAVY,
        )
        y += 13.0
        for sname, surl in linked_stmts:
            p1.insert_text(
                (margin, y),
                f"• {sname}  -  {surl}",
                fontsize=7.6,
                fontname="helv",
                color=LINK_BLUE,
            )
            p1.insert_link(
                {
                    "kind": pymupdf.LINK_URI,
                    "from": pymupdf.Rect(margin, y - 9.0, a4_w - margin, y + 3.0),
                    "uri": surl,
                }
            )
            y += 12.0
        y += 6.0

    notes_lines = [
        "Notes:",
        "• Each following evidence section pairs the original vendor invoice/receipt "
        "with the matched bank statement page.",
        "• Matched debit card transactions (including split cloud threshold charges) "
        "are highlighted in red automatically.",
    ]
    if has_receipt_links or linked_stmts:
        notes_lines.append(
            "• Click any blue filename, Bank Ref, or statement link to open/download "
            "the original PDF on Drive."
        )
    for it in unmatched_items:
        notes_lines.append(
            f"• Pending bank statement match: {it['project']} ({it['invoice_file']}, "
            f"{float(it['invoice_amount']):,.2f} {it['currency']} / "
            f"{float(it['paid_thb']):,.2f} {curr})."
        )
    for nl in notes_lines:
        p1.insert_text(
            (margin, y),
            nl,
            fontsize=8.0,
            fontname=("hebo" if nl == "Notes:" else "helv"),
            color=TEXT_MUTED,
        )
        y += 13.0

    p1.insert_text(
        (margin, a4_h - 22.0),
        f"{settings.report_footer}  •  Page 1",
        fontsize=7.5,
        fontname="helv",
        color=TEXT_MUTED,
    )

    # ---- Evidence pages ----
    kbank_cache: dict[str, pathlib.Path] = {
        p.name: p
        for p in (ws.statements_dir.glob("*.pdf") if ws.statements_dir.exists() else [])
        if detect_pdf_provider(p, registry, receipts_dir=ws.receipts_dir)[0] == "kbank"
    }
    page_counter = 1

    for bl in sorted(grouped.keys()):
        for it in grouped[bl]:
            fname = str(it["invoice_file"])
            if fname not in receipt_index:
                continue
            inv_path = receipt_index[fname][1]

            subtitle = (
                f"{bl}  |  Date: {it['invoice_date']}  |  "
                f"Invoice: {float(it['invoice_amount']):,.2f} {it['currency']}  |  "
                f"Paid: {float(it['paid_thb']):,.2f} {curr}  |  "
                f"Ref: {it['kbank_refs'] or 'Pending stmt'}"
            )

            if inv_path.suffix.lower() == ".pdf":
                src = pymupdf.open(inv_path)
                if it["provider"] == "GCP":
                    embed_pages = list(range(len(src)))
                elif it["provider"] == "AWS":
                    embed_pages = [0] + ([3] if len(src) >= 4 else [])
                else:
                    embed_pages = list(range(min(len(src), 2)))
                for sp_idx in embed_pages:
                    ep = out_doc.new_page(width=a4_w, height=a4_h)
                    page_counter += 1
                    add_header_bar(
                        ep,
                        f"{it['project']} — Invoice ({fname}, p.{sp_idx + 1})",
                        subtitle,
                        drive_url=str(it.get("drive_url") or ""),
                    )
                    ep.show_pdf_page(
                        pymupdf.Rect(24, 66, a4_w - 24, a4_h - 32),
                        src,
                        sp_idx,
                        keep_proportion=True,
                    )
                    ep.insert_text(
                        (margin, a4_h - 18.0),
                        f"{settings.report_footer}  •  Page {page_counter}",
                        fontsize=7.5,
                        fontname="helv",
                        color=TEXT_MUTED,
                    )
                src.close()
            else:
                ep = out_doc.new_page(width=a4_w, height=a4_h)
                page_counter += 1
                add_header_bar(
                    ep,
                    f"{it['project']} — Payment Receipt ({fname})",
                    subtitle,
                    drive_url=str(it.get("drive_url") or ""),
                )
                ep.insert_image(
                    pymupdf.Rect(30, 74, a4_w - 30, a4_h - 40),
                    filename=str(inv_path),
                    keep_proportion=True,
                )
                ep.insert_text(
                    (margin, a4_h - 18.0),
                    f"{settings.report_footer}  •  Page {page_counter}",
                    fontsize=7.5,
                    fontname="helv",
                    color=TEXT_MUTED,
                )

            by_stmt: dict[tuple[str, int], list[list[float]]] = defaultdict(list)
            for t in it.get("matched_txns", []):
                by_stmt[(str(t["statement_file"]), int(t["page_idx"]))].append(list(t["bbox"]))

            for (stmt_name, sp_idx), bboxes in sorted(by_stmt.items()):
                kpdf = kbank_cache.get(stmt_name)
                if not kpdf:
                    continue
                img_bytes = render_annotated_kbank_page(kpdf, sp_idx, bboxes, dpi=180)
                kp = out_doc.new_page(width=a4_w, height=a4_h)
                page_counter += 1
                add_header_bar(
                    kp,
                    f"{it['project']} — Statement Proof ({stmt_name})",
                    f"Highlighted row(s): {it['kbank_refs']}  |  "
                    f"Matched Total: {float(it['paid_thb']):,.2f} {curr}",
                    drive_url=used_statements.get(stmt_name, ""),
                )
                kp.insert_image(
                    pymupdf.Rect(24, 66, a4_w - 24, a4_h - 32),
                    stream=img_bytes,
                    keep_proportion=True,
                )
                kp.insert_text(
                    (margin, a4_h - 18.0),
                    f"{settings.report_footer}  •  Page {page_counter}",
                    fontsize=7.5,
                    fontname="helv",
                    color=TEXT_MUTED,
                )

    out_doc.save(out_pdf, deflate=True, garbage=3)
    out_doc.close()
    click.secho(
        f"Wrote {out_pdf} ({out_pdf.stat().st_size} bytes, {page_counter} pages)",
        fg="green",
    )
    return out_pdf
