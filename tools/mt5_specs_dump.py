"""
mt5_specs_dump.py — runs *inside* the MetaTrader 5 Wine bottle (Windows CPython
that ships with the MT5 terminal) and dumps the full broker symbol catalogue
with contract specifications to a JSON file.

    wine python.exe Z:\\...\\tools\\mt5_specs_dump.py Z:\\...\\out.json

Called by aytalgo.symbols.sync_from_broker() — you never run this by hand
unless you are debugging the sync.

Output rows: name, path, digits, point, spread, trade_mode, contract,
vol_min, vol_max, vol_step, stops_level, freeze_level, currency_profit,
filling_mode (bitmask 1=FOK 2=IOC 4=RETURN), value_per_unit (USD P&L of a
1.0 price move for 1.00 lot, straight from order_calc_profit), margin_per_lot.
"""
import json
import sys
import time

import MetaTrader5 as mt5


def main(out_path: str) -> int:
    ok = mt5.initialize(path=r"C:\Program Files\MetaTrader 5\terminal64.exe")
    if not ok:
        print("ERROR initialize:", mt5.last_error())
        return 2
    ai = mt5.account_info()
    meta = {
        "login": getattr(ai, "login", ""), "server": getattr(ai, "server", ""),
        "currency": getattr(ai, "currency", ""), "leverage": getattr(ai, "leverage", 0),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "MetaTrader5 python (mt5.symbols_get + order_calc_profit)",
    }
    syms = mt5.symbols_get() or []
    out, missing = [], 0
    for s in syms:
        rec = {
            "name": s.name, "path": s.path, "digits": s.digits, "point": s.point,
            "spread": s.spread, "trade_mode": s.trade_mode, "contract": s.trade_contract_size,
            "vol_min": s.volume_min, "vol_max": s.volume_max, "vol_step": s.volume_step,
            "stops_level": s.trade_stops_level, "freeze_level": s.trade_freeze_level,
            "currency_profit": s.currency_profit,
            # filling bitmask (1=FOK 2=IOC 4=RETURN) — drives the order-filling
            # ladder in mt5link.py (fixes "unsupported filling mode" / 10030)
            "filling_mode": int(getattr(s, "filling_mode", 0) or 0),
        }
        try:
            tick = mt5.symbol_info_tick(s.name)
            if tick and tick.ask and tick.bid and s.trade_mode != 0:
                p = (tick.ask + tick.bid) / 2.0
                vol = max(s.volume_min, s.volume_step)
                dp = max(p * 0.01, s.point)
                prof = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, s.name, vol, p, p + dp)
                if prof is not None:
                    rec["value_per_unit"] = round(prof / dp / vol, 8)
                marg = mt5.order_calc_margin(mt5.ORDER_TYPE_BUY, s.name, vol, p)
                if marg is not None:
                    rec["margin_per_lot"] = round(marg / vol, 4)
            elif not rec.get("value_per_unit"):
                missing += 1
        except Exception as exc:  # noqa: BLE001
            rec["err"] = str(exc)[:80]
        out.append(rec)
    blob = {"meta": {**meta, "count": len(out), "no_quote": missing}, "symbols": out}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(blob, fh, separators=(",", ":"))
    print("wrote %d symbols to %s" % (len(out), out_path))
    mt5.shutdown()
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else r"Z:\tmp\aytatm_catalog.json"
    sys.exit(main(target))
