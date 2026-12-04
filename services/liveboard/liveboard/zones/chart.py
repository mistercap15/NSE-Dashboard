"""Draw a 5-minute cash chart with order blocks, gaps and liquidity.

matplotlib is imported inside the function so the API process does not need it.
"""

from __future__ import annotations

from pathlib import Path


def render_payload(payload: dict, path: str | Path) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    candles = payload.get("candles_5m") or []
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(14, 6.5), dpi=120)
    fig.patch.set_facecolor("#0e1116")
    ax.set_facecolor("#0e1116")
    if not candles:
        ax.set_title(payload.get("symbol") or "no candles", color="#e6edf3")
        fig.savefig(path, facecolor=fig.get_facecolor())
        plt.close(fig)
        return path

    xs = list(range(len(candles)))
    t_index = {c["t"]: i for i, c in enumerate(candles)}
    width = 0.62
    for i, c in enumerate(candles):
        up = c["c"] >= c["o"]
        color = "#3dd68c" if up else "#f07178"
        ax.plot([i, i], [c["l"], c["h"]], color=color, linewidth=0.8, solid_capstyle="round")
        body_bot = min(c["o"], c["c"])
        body_h = max(abs(c["c"] - c["o"]), (c["h"] - c["l"]) * 0.02)
        ax.add_patch(Rectangle((i - width / 2, body_bot), width, body_h, facecolor=color, edgecolor=color, linewidth=0.4))

    def span(t0, t1):
        a = t_index.get(t0, 0)
        b = t_index.get(t1, xs[-1]) if t1 else xs[-1]
        return a, max(a + 0.4, b)

    for z in payload.get("order_blocks") or []:
        color = "#1f6feb" if z["side"] == "bullish" else "#a371f7"
        end = z.get("invalidated_at") or z.get("mitigated_at")
        a, b = span(z["t"], end)
        alpha = 0.28 if z.get("status") == "active" else 0.10
        ax.add_patch(Rectangle((a, z["bottom"]), b - a, z["top"] - z["bottom"],
                               facecolor=color, edgecolor=color, alpha=alpha, linewidth=0.6, zorder=0))
    for z in payload.get("fvgs") or []:
        color = "#d4a017" if z["side"] == "bullish" else "#e07a3d"
        a, b = span(z["t"], z.get("filled_at"))
        alpha = 0.22 if z.get("status") == "active" else 0.08
        ax.add_patch(Rectangle((a, z["bottom"]), max(0.6, b - a), z["top"] - z["bottom"],
                               facecolor=color, edgecolor=color, alpha=alpha, linewidth=0.4, zorder=0))

    keep_kinds = {"pdh", "pdl", "orh", "orl", "equal_highs", "equal_lows"}
    for lv in payload.get("liquidity") or []:
        if lv["kind"] not in keep_kinds and lv.get("swept"):
            continue
        if lv["kind"].startswith("swing") and lv.get("swept"):
            continue
        style = "--" if lv.get("swept") else "-"
        color = "#8b949e" if lv["side"] == "buy" else "#6e7681"
        if lv["kind"] in ("pdh", "pdl", "orh", "orl"):
            color = "#f0c14d" if lv["side"] == "buy" else "#79c0ff"
        ax.axhline(lv["price"], color=color, linestyle=style, linewidth=0.6, alpha=0.7, zorder=1)
        ax.text(xs[-1] + 0.3, lv["price"], lv["kind"], color=color, fontsize=7, va="center")

    for ev in payload.get("structure") or []:
        i = t_index.get(ev["t"])
        if i is None:
            continue
        marker = "^" if ev["side"] == "bullish" else "v"
        color = "#3dd68c" if ev["kind"] == "BOS" else "#ffb020"
        ax.scatter([i], [ev["price"]], marker=marker, s=28, color=color, zorder=3)
        ax.text(i, ev["price"], ev["kind"], color=color, fontsize=7, ha="left", va="bottom")

    entry = payload.get("entry")
    if entry and entry.get("entry") is not None:
        ax.axhline(entry["entry"], color="#3dd68c", linewidth=1.0)
        ax.axhline(entry["stop"], color="#f07178", linewidth=1.0)
        ax.axhline(entry["target"], color="#79c0ff", linewidth=1.0)
        ax.text(0.2, entry["entry"], f"entry {entry['entry']}  R:R {entry['rr']}", color="#e6edf3", fontsize=8)

    sym = payload.get("symbol") or ""
    session = payload.get("session") or ""
    n_ob = len(payload.get("order_blocks") or [])
    n_fvg = len(payload.get("fvgs") or [])
    ax.set_title(f"{sym}  {session}  5m  OBs {n_ob}  FVGs {n_fvg}", color="#e6edf3", loc="left", fontsize=12)
    ax.set_xlim(-1, len(candles) + 3)
    ax.tick_params(colors="#8b949e")
    for spine in ax.spines.values():
        spine.set_color("#21262d")
    step = max(1, len(candles) // 8)
    ax.set_xticks(xs[::step])
    ax.set_xticklabels([candles[i]["t"] for i in xs[::step]], rotation=0, fontsize=8)
    ax.set_ylabel("price", color="#8b949e")
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path
