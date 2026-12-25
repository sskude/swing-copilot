import pandas_market_calendars as mcal

_NYSE = mcal.get_calendar("XNYS")

def get_nyse_session(date_ny):
    """Returns (is_open_day, open_dt_ny, close_dt_ny) in America/New_York timezone."""
    day_s = date_ny.strftime("%Y-%m-%d")
    sched = _NYSE.schedule(start_date=day_s, end_date=day_s)
    if sched.empty:
        return False, None, None
    open_dt = sched.iloc[0]["market_open"].tz_convert(date_ny.tzinfo)
    close_dt = sched.iloc[0]["market_close"].tz_convert(date_ny.tzinfo)
    return True, open_dt, close_dt

def count_nyse_sessions(start_date_str, end_date_str):
    """Counts actual NYSE trading days strictly after start_date_str up to end_date_str."""
    if not start_date_str or end_date_str <= start_date_str:
        return 0
    sched = _NYSE.schedule(start_date=start_date_str, end_date=end_date_str)
    return sum(1 for d in sched.index.strftime("%Y-%m-%d") if d > start_date_str)
