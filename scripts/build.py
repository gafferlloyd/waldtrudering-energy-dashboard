"""
Main build orchestrator.

Usage:
    python scripts/build.py [--skip-fetch] [--output-dir OUTPUT]

Steps:
  1. Fetch fresh data from Google Sheets
  2. Process data
  3. Generate Plotly charts
  4. Render HTML template
  5. Write output/index.html
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-fetch", action="store_true",
                        help="Use cached data; skip Google Sheets download")
    parser.add_argument("--output-dir", default=str(ROOT / "output"))
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = ROOT / "cache"

    # ── 1. Fetch ──────────────────────────────────────────────────────────────
    if not args.skip_fetch:
        print("Step 1: Fetching data from Google Sheets…")
        import fetch_data
        ok = fetch_data.main(cache_dir)
        if not ok:
            print("  Warning: fetch failed — using cached/archive data only")
    else:
        print("Step 1: Skipped (--skip-fetch)")

    # ── 1b. Fetch DWD airport weather ────────────────────────────────────────
    if not args.skip_fetch:
        print("Step 1c: Fetching DWD München-Flughafen weather…")
        import fetch_dwd_weather
        fetch_dwd_weather.fetch(cache_dir)

        print("Step 1d: Fetching LMU Munich-city sunshine backfill…")
        import fetch_lmu_sunshine
        fetch_lmu_sunshine.fetch(cache_dir)

        print("Step 1e: Fetching LMU SVG sunshine gap-fill (for dates 1c+1d still miss)…")
        import fetch_lmu_svg_sunshine
        fetch_lmu_svg_sunshine.fetch(cache_dir)

        print("Step 1f: Fetching Open-Meteo historical irradiance…")
        import fetch_openmeteo_historical
        fetch_openmeteo_historical.fetch(cache_dir)

    # ── 2. Process ────────────────────────────────────────────────────────────
    print("Step 2: Processing data…")
    import process
    data = process.run(data_dir=ROOT / "data", cache_dir=cache_dir)
    daily = data["daily"]
    print(f"  {len(daily):,} daily rows from {daily.index[0].date()} to {daily.index[-1].date()}")
    print(f"  Hot-water baseline: {data['hot_water_kwh']:10.2f} kWh/day")

    # ── 3. Charts ─────────────────────────────────────────────────────────────
    print("Step 3: Generating charts…")
    import generate_charts
    charts = generate_charts.build_all(data)
    print(f"  {len(charts)} charts generated")

    import weather_records
    records = weather_records.compute(data["weather_dwd"])

    # ── 4. Summary stats ──────────────────────────────────────────────────────
    cfg = data["config"]

    # Latest daily value (NaN days skipped; zero is valid — e.g. no gas in summer)
    def last_nonzero(col):
        s = daily[col].dropna()
        return float(s.iloc[-1]) if len(s) else 0.0

    def annual(col):
        s = daily[col].dropna()
        return float(s.iloc[-1]) if len(s) else 0.0

    # 7-day average; zeros are real consumption, NaN is missing data.
    # If a NaN appears within the window (e.g. meter changeover), only
    # average from the most recent contiguous block after the last NaN.
    def avg7(col):
        s = daily[col]
        if len(s.dropna()) == 0:
            return 0.0
        window = s.iloc[-7:]
        nans = window[window.isna()].index
        block = window[window.index > nans[-1]] if len(nans) else window
        valid = block.dropna()
        return float(valid.mean()) if len(valid) else 0.0

    # Sum of 7 days ending `offset_days` before the latest date.
    # Resets at NaN boundaries so meter changeovers don't mix eras.
    def sum7_at(col, offset_days=0):
        s = daily[col]
        end_date = s.index[-1] - timedelta(days=offset_days)
        window = s.loc[:end_date].iloc[-7:]
        nans = window[window.isna()].index
        block = window[window.index > nans[-1]] if len(nans) else window
        valid = block.dropna()
        return float(valid.sum()) if len(valid) >= 4 else None

    # Value of a rolling-annual column `offset_days` before the latest date
    def annual_at(col, offset_days=0):
        s = daily[col].dropna()
        if len(s) == 0:
            return None
        if offset_days == 0:
            return float(s.iloc[-1])
        target = s.index[-1] - timedelta(days=offset_days)
        available = s[s.index <= target]
        return float(available.iloc[-1]) if len(available) > 0 else None

    def trend_pct(current, previous):
        if current is None or previous is None or previous == 0:
            return None
        return round((current - previous) / abs(previous) * 100, 1)

    _water_rolling = daily["use_water_m3"].rolling(365, min_periods=180).sum().dropna()
    _water_now  = float(_water_rolling.iloc[-1]) if len(_water_rolling) else None
    _water_prev_s = _water_rolling[_water_rolling.index <= _water_rolling.index[-1] - timedelta(days=365)] \
                    if len(_water_rolling) else None
    _water_prev = float(_water_prev_s.iloc[-1]) if _water_prev_s is not None and len(_water_prev_s) > 0 else None
    water_annual_trend = trend_pct(_water_now, _water_prev)

    stats = {
        "meter_last_date":   data["meter_raw"].index.max().strftime("%d %b %Y"),
        "weather_last_date": data["weather_dwd"].index.max().strftime("%d %b %Y"),
        "last_date_iso":     daily.index[-1].strftime("%Y-%m-%d"),
        "build_time":        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        # Daily (last non-zero reading / 7-day avg)
        "gas_daily_kwh":     round(last_nonzero("use_gas_kwh"), 1),
        "gas_daily7_kwh":    round(avg7("use_gas_kwh"), 1),
        "elec_daily_kwh":    round(last_nonzero("use_elec_kwh"), 1),
        "elec_daily7_kwh":   round(avg7("use_elec_kwh"), 1),
        "water_daily_m3":    round(last_nonzero("use_water_m3"), 3),
        "water_daily7_m3":   round(avg7("use_water_m3"), 3),
        # Annual (rolling 365-day)
        "gas_annual_mwh":    round(annual("gas_annual_kwh") / 1000, 3),
        "elec_annual_mwh":   round(annual("elec_annual_kwh") / 1000, 3),
        "water_annual_m3":   round(daily["use_water_m3"].rolling(365, min_periods=180).sum().dropna().iloc[-1], 0)
                             if daily["use_water_m3"].rolling(365, min_periods=180).sum().dropna().any() else 0,
        "annual_cost_eur":   round(annual("cost_total_annual")),
        "efficiency_kwh_m2":     round(annual("efficiency_3yr_kwh_m2"), 1),
        "efficiency_1yr_kwh_m2": round(annual("efficiency_kwh_m2"), 1),
        "efficiency_1yr_kwh_m2": round(annual("efficiency_kwh_m2"), 1),
        "hot_water_kwh":     round(data["hot_water_kwh"], 1),
        # Trend vs same period 1 year ago (percentage change, None if unavailable)
        "gas_7d_trend":      trend_pct(sum7_at("use_gas_kwh"), sum7_at("use_gas_kwh", 365)),
        "elec_7d_trend":     trend_pct(sum7_at("use_elec_kwh"), sum7_at("use_elec_kwh", 365)),
        "water_7d_trend":    trend_pct(sum7_at("use_water_m3"), sum7_at("use_water_m3", 365)),
        "gas_annual_trend":  trend_pct(annual_at("gas_annual_kwh"), annual_at("gas_annual_kwh", 365)),
        "elec_annual_trend":    trend_pct(annual_at("elec_annual_kwh"), annual_at("elec_annual_kwh", 365)),
        "water_annual_trend":   water_annual_trend,
        "cost_annual_trend":    trend_pct(annual_at("cost_total_annual"), annual_at("cost_total_annual", 365)),
        # Solar export (new from 2026-07-07; trend will be None until a full year of data)
        "export_daily7_kwh":    round(avg7("use_elec_export_kwh"), 1),
        "export_annual_kwh":    round(annual("elec_export_annual_kwh"), 0),
        "export_annual_trend":  trend_pct(annual_at("elec_export_annual_kwh"), annual_at("elec_export_annual_kwh", 365)),
    }

    # PV "not captured" — confirmed export-cap clipping only (a floor, not a
    # full accounting; see compute_pv_clipping_kwh's docstring). None if the
    # goodwe DB/irradiance table wasn't reachable.
    pv_clipping_kwh = data.get("pv_clipping_kwh")
    pv_actual_total_kwh = daily["pv_energy_total_kwh"].dropna().sum()
    if pv_clipping_kwh is not None and pv_actual_total_kwh > 0:
        stats["pv_not_captured_pct"] = round(100 * pv_clipping_kwh / (pv_actual_total_kwh + pv_clipping_kwh), 1)
    else:
        stats["pv_not_captured_pct"] = None

    # Cumulative solar annuity — annual() returns 0.0 (not None) for an
    # all-NaN column, so the "no PV data at all" case needs its own check.
    stats["solar_annuity_cumulative_eur"] = (
        round(annual("annuity_cumulative_eur"))
        if daily["annuity_cumulative_eur"].notna().any() else None
    )

    # ── 5. Render HTML ────────────────────────────────────────────────────────
    # Weather Overview lives on its own page — everything else stays on the
    # main energy dashboard.
    print("Step 4: Rendering HTML…")
    weather_charts = [c for c in charts if c["id"] == "chart_weather"]
    main_charts    = [c for c in charts if c["id"] != "chart_weather"]

    for page, page_charts, filename, page_records in [
        ("energy",  main_charts,    "index.html",   None),
        ("weather", weather_charts, "weather.html", records),
        ("pv",      [],             "pv.html",      None),
    ]:
        html = render_html(page_charts, stats, page=page, records=page_records)
        out_path = output_dir / filename
        out_path.write_text(html, encoding="utf-8")
        print(f"  Written: {out_path}  ({out_path.stat().st_size:,} bytes)")
    # PV heatmap graphics (polar view: pv_heatmap_*.png; cos-AOI Cartesian
    # view: pv_cosaoi_*.png) are rendered by goodwe_solar (pv_heatmap.py) and
    # committed to data/
    import shutil
    for pattern in ("pv_heatmap_*.png", "pv_cosaoi_*.png", "pv_elaz_*.png", "pv_time_*.png", "potential_yield.png"):
        for png in (ROOT / "data").glob(pattern):
            shutil.copy(png, output_dir / png.name)
    print("Done.")


def render_html(charts: list[dict], stats: dict, page: str = "energy", records: dict | None = None) -> str:
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(str(ROOT / "web")))
    template = env.get_template("template.html")
    return template.render(charts=charts, stats=stats, page=page, records=records)


if __name__ == "__main__":
    main()
