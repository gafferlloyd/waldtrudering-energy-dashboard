#!/usr/bin/env bash
# Runs on Agando (where goodwe_solar/data.db actually lives), NOT on XPS —
# unlike daily_update.sh, this needs local access to the SQLite DB, which XPS
# doesn't have. Scheduled via goodwe-snapshot-push.timer, shortly after
# goodwe-daily-rollup.timer (00:10 Europe/Berlin) writes that day's rollup row.

REPO=/home/gareth/garching-energy-dashboard
LOG=$REPO/logs/goodwe_snapshot_push.log

mkdir -p "$(dirname "$LOG")"
exec >> "$LOG" 2>&1

echo ""
echo "=== $(date -u '+%Y-%m-%d %H:%M:%S UTC') ==="

cd "$REPO"

if git pull --ff-only 2>&1; then
    echo "git pull: ok"
else
    echo "WARNING: git pull failed — aborting to avoid a diverged push"
    exit 1
fi

if /usr/bin/python3 scripts/export_goodwe_snapshot.py; then
    echo "Snapshot export: ok"
else
    echo "ERROR: snapshot export failed — aborting"
    exit 1
fi

# ICE fuel log snapshot (picks up new V60CC fills from the Google Sheet; 2026-11-02)
/usr/bin/python3 scripts/export_ice_fuel_snapshot.py >/dev/null 2>&1 && echo "ICE fuel snapshot: ok" || echo "WARNING: ICE fuel export failed"

# Measured PV-output heatmaps (all-time / 3y / 1y) rendered from goodwe_solar's data.db:
# the panel-frame polar view, the azimuth/AOI Cartesian view, and the Potential view (best
# value at any worse angle of incidence on the same bearing, propagated toward boresight,
# masked to the az/el footprint actually measured so far). Each at two colour
# scales: the default 10kW, and 7kW -- the inverter's feed-in is curtailed to roughly 7kW,
# so the 10kW scale alone compresses most real variation below that plateau into a narrow
# red band.
PV_PNGS=""
for vb in "polar pv_heatmap" "cart pv_cosaoi" "elaz pv_elaz" "potential pv_heatmap_potential"; do
    set -- $vb; view=$1; base=$2
    for w in all 3y 1y; do
        for cs in "10000 " "7000 _7kw"; do
            set -- $cs; cap=$1; suffix=$2
            png="$REPO/data/${base}_${w}${suffix}.png"
            if /usr/bin/python3 /home/gareth/goodwe_solar/pv_heatmap.py --window "$w" --view "$view" --cap "$cap" --out "$png" >/dev/null 2>&1; then
                echo "Heatmap $w ($view, ${cap}W): ok"
            else
                echo "WARNING: heatmap $w ($view, ${cap}W) render failed"
            fi
            PV_PNGS="$PV_PNGS data/${base}_${w}${suffix}.png"
        done
    done
done

# Contour variants (1 kW iso-power lines over the heatmap) for the Potential and AOI views.
for vb in "cart pv_cosaoi" "elaz pv_elaz" "potential pv_heatmap_potential"; do
    set -- $vb; view=$1; base=$2
    for w in all 3y 1y; do
        for cs in "10000 " "7000 _7kw"; do
            set -- $cs; cap=$1; suffix=$2
            png="$REPO/data/${base}_${w}${suffix}_contours.png"
            if /usr/bin/python3 /home/gareth/goodwe_solar/pv_heatmap.py --window "$w" --view "$view" --cap "$cap" --contours --out "$png" >/dev/null 2>&1; then
                echo "Heatmap $w ($view, ${cap}W, contours): ok"
            else
                echo "WARNING: heatmap $w ($view, ${cap}W, contours) render failed"
            fi
            PV_PNGS="$PV_PNGS data/${base}_${w}${suffix}_contours.png"
        done
    done
done
# Potential (max-hold) variants of the AOI and El/Az views, plain and with 1 kW contours.
for vb in "cart pv_cosaoi_potential" "elaz pv_elaz_potential"; do
    set -- $vb; view=$1; base=$2
    for w in all 3y 1y; do
        for cs in "10000 " "7000 _7kw"; do
            set -- $cs; cap=$1; suffix=$2
            for ct in "" "_contours"; do
                png="$REPO/data/${base}_${w}${suffix}${ct}.png"
                flag=""; [ -n "$ct" ] && flag="--contours"
                if /usr/bin/python3 /home/gareth/goodwe_solar/pv_heatmap.py --window "$w" --view "$view" --cap "$cap" --potential $flag --out "$png" >/dev/null 2>&1; then
                    echo "Heatmap $w ($view potential, ${cap}W${ct}): ok"
                else
                    echo "WARNING: heatmap $w ($view potential, ${cap}W${ct}) render failed"
                fi
                PV_PNGS="$PV_PNGS data/${base}_${w}${suffix}${ct}.png"
            done
        done
    done
done
# Potential / cos(AOI) (face-on-equivalent) variants: fixed 4-14 kW scale, so no 7 kW variants.
for vb in "polar pv_heatmap_potential_norm" "cart pv_cosaoi_potential_norm" "elaz pv_elaz_potential_norm"; do
    set -- $vb; view=$1; base=$2
    for w in all 3y 1y; do
        for ct in "" "_contours"; do
            png="$REPO/data/${base}_${w}${ct}.png"
            flag=""; [ -n "$ct" ] && flag="--contours"
            if /usr/bin/python3 /home/gareth/goodwe_solar/pv_heatmap.py --window "$w" --view "$view" --potential --norm $flag --out "$png" >/dev/null 2>&1; then
                echo "Heatmap $w ($view potential/cos${ct}): ok"
            else
                echo "WARNING: heatmap $w ($view potential/cos${ct}) render failed"
            fi
            PV_PNGS="$PV_PNGS data/${base}_${w}${ct}.png"
        done
    done
done
# Potential (lines) vs actual (bars) daily yield over the year; same chart as the local almanac.
if /usr/bin/python3 /home/gareth/goodwe_solar/potential_yield.py --out-prefix "$LOG.potential_yield" >/dev/null 2>&1 \
        && cp "$LOG.potential_yield.png" "$REPO/data/potential_yield.png"; then
    echo "Potential yield chart: ok"
    PV_PNGS="$PV_PNGS data/potential_yield.png"
else
    echo "WARNING: potential yield chart render failed"
fi

# UTC time vs date view: measured (7/10 kW), potential (with/without contours), potential / cos(AOI).
render_time() {   # $1 = output name, rest = pv_heatmap.py options
    local name=$1; shift
    if /usr/bin/python3 /home/gareth/goodwe_solar/pv_heatmap.py --view time "$@" --out "$REPO/data/$name.png" >/dev/null 2>&1; then
        echo "Heatmap $name: ok"
    else
        echo "WARNING: heatmap $name render failed"
    fi
    PV_PNGS="$PV_PNGS data/$name.png"
}
for w in all 3y 1y; do
    for cs in "10000 " "7000 _7kw"; do
        set -- $cs; cap=$1; suffix=$2
        render_time "pv_time_${w}${suffix}" --window "$w" --cap "$cap"
        render_time "pv_time_potential_${w}${suffix}" --window "$w" --cap "$cap" --potential
        render_time "pv_time_potential_${w}${suffix}_contours" --window "$w" --cap "$cap" --potential --contours
    done
    render_time "pv_time_potential_norm_${w}" --window "$w" --potential --norm
    render_time "pv_time_potential_norm_${w}_contours" --window "$w" --potential --norm --contours
done

if ! git diff --quiet -- data/goodwe_rollup_snapshot.csv data/ice_fuel_archive.csv || [ -n "$(git status --porcelain -- $PV_PNGS)" ]; then
    git add data/goodwe_rollup_snapshot.csv data/ice_fuel_archive.csv $PV_PNGS
    if git commit -m "Update goodwe rollup snapshot and PV heatmaps" 2>&1 && git push 2>&1; then
        echo "Snapshot commit+push: ok"
    else
        echo "WARNING: snapshot commit/push failed"
    fi
else
    echo "Snapshot unchanged — nothing to commit"
fi

echo "=== Done ==="
