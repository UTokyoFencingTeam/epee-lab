"""API usage ledger, monthly budget guard and pre-run cost estimates."""
from __future__ import annotations

from . import config, db, jobs


class BudgetExceeded(jobs.Hold):
    """Parks the job (status=held) until the budget is raised; never counts as a failure."""


def record(provider: str, model: str | None = None, input_tokens: int = 0, output_tokens: int = 0,
           units: float = 0, job_id: int | None = None, note: str | None = None) -> float:
    cost = 0.0
    if provider == "gemini" and model and config.GEMINI_TIER != "free":
        pin, pout = config.price(model)
        cost = input_tokens / 1e6 * pin + output_tokens / 1e6 * pout
    con = db.get()
    con.execute("INSERT INTO api_usage(provider,model,units,input_tokens,output_tokens,cost_usd,job_id,note) VALUES(?,?,?,?,?,?,?,?)",
                (provider, model, units, input_tokens, output_tokens, cost, job_id, note))
    con.commit()
    return cost


def month_spend() -> float:
    r = db.get().execute("SELECT COALESCE(SUM(cost_usd),0) FROM api_usage WHERE ts >= strftime('%Y-%m-01','now')").fetchone()
    return float(r[0])


def today_spend() -> float:
    r = db.get().execute("SELECT COALESCE(SUM(cost_usd),0) FROM api_usage WHERE date(ts)=date('now')").fetchone()
    return float(r[0])


def youtube_units_today() -> float:
    # YouTube quota resets at midnight Pacific; approximate with UTC-8
    r = db.get().execute("SELECT COALESCE(SUM(units),0) FROM api_usage WHERE provider='youtube' "
                         "AND date(ts,'-8 hours')=date('now','-8 hours')").fetchone()
    return float(r[0])


def budget() -> float:
    v = db.setting("monthly_budget_usd")
    return float(v) if v is not None else config.DEFAULT_MONTHLY_BUDGET_USD


def gemini_video_seconds_today() -> float:
    r = db.get().execute("SELECT COALESCE(SUM(units),0) FROM api_usage WHERE provider='gemini' "
                         "AND date(ts,'-8 hours')=date('now','-8 hours')").fetchone()
    return float(r[0])


def guard(estimate_usd: float, video_seconds: float = 0) -> None:
    """Paid tier: stop if the monthly budget would be exceeded (budget 0 = disabled).
    Free tier: costs nothing; wait until tomorrow when the daily YouTube allowance would be exceeded."""
    if config.GEMINI_TIER == "free":
        if gemini_video_seconds_today() + video_seconds > config.FREE_YT_SECONDS_PER_DAY:
            raise jobs.Retry("Gemini free tier: daily YouTube allowance (8h) reached; resuming tomorrow", 6 * 3600)
        return
    b = budget()
    if b <= 0:
        raise BudgetExceeded("月間予算が0（有料API無効）です。管理画面または cli.py budget で設定してください。")
    if month_spend() + estimate_usd > b:
        raise BudgetExceeded(f"月間予算超過: 使用済 ${month_spend():.2f} + 見込 ${estimate_usd:.2f} > 予算 ${b:.2f}")


def estimate_video_usd_display(duration_s: int, **kw) -> float:
    return 0.0 if config.GEMINI_TIER == "free" else estimate_video(duration_s, **kw)


def estimate_video(duration_s: int, model: str | None = None, resolution: str = "low",
                   out_tokens: int = 8000, prompt_tokens: int = 2500) -> float:
    model = model or config.GEMINI_VIDEO_MODEL
    pin, pout = config.price(model)
    tin = duration_s * config.VIDEO_TOKENS_PER_SEC[resolution] + prompt_tokens
    return tin / 1e6 * pin + out_tokens / 1e6 * pout


def by_model_month() -> dict:
    return {r[0] or r[1]: round(r[2], 4) for r in db.get().execute(
        "SELECT model, provider, SUM(cost_usd) FROM api_usage WHERE ts >= strftime('%Y-%m-01','now') GROUP BY model, provider")}
