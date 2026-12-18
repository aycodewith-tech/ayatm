"""
AYT ATM — AI Trading Desk for MetaTrader 5
==========================================
A professional multi-agent MetaTrader 5 trading platform.

Subagents
---------
    Researcher   -> scans the market / watchlist, builds the context brief
    Analyst      -> finds & scores setups on HTF + LTF
    RiskManager  -> broker-spec position sizing, TP/SL geometry, guard rails
    Supervisor   -> final confirmation gate + order execution + audit trail
    Agent O      -> the AI trader: 4 personas, reads charts with the LLM,
                    decides, executes and manages its own trades

Modes
-----
    Auto Mode      : the 4 subagents run the full pipeline on the watchlist
    Strategy Mode  : the user's own strategy text is understood (LLM) -> rules
    Grind Mode     : profit-target driven aggressive compounding engine
    Agent O        : AI-driven trading — Scalper / Intraday / Day Trader / Swing

Pure standard-library at runtime (plus optional pywebview), so it runs
identically on macOS and Windows.
"""

__version__ = "2.4.0"
__app_name__ = "AYT ATM"
