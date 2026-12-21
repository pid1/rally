#!/bin/bash
set -e

# Run all migrations (idempotent)
if ! python migrations/run_migrations.py; then
    echo "✗ Migrations failed - exiting"
    exit 1
fi

# Initialize database schema (idempotent - creates missing tables)
echo ""
echo "Initializing database schema..."
python -c 'from rally.database import init_db; init_db()'
echo "✓ Database ready"

# Start the scheduled generator in the background
(
  echo "Starting scheduled generator (runs at 4:00 AM in configured timezone)"
  LAST_RUN_DATE=""
  
  while true; do
    # The family's timezone, by the same rule the app uses: the Settings row,
    # then config.toml, then UTC (rally.utils.settings.resolve_timezone_name)
    LOCAL_TZ=$(python -c "from rally.utils.settings import configured_timezone_name; print(configured_timezone_name())" 2>/dev/null || echo "UTC")
    
    # Get current hour and date in the configured timezone
    current_hour=$(TZ="$LOCAL_TZ" date +%H)
    current_date=$(TZ="$LOCAL_TZ" date +%Y-%m-%d)
    
    # Check if it's 4:00 AM in local timezone AND we haven't run today
    if [ "$current_hour" = "04" ] && [ "$current_date" != "$LAST_RUN_DATE" ]; then
      echo "$(date): Running scheduled dashboard generation for $current_date..."
      python -m rally.generator || echo "$(date): Generation failed"
      LAST_RUN_DATE="$current_date"
      echo "$(date): Generation complete. Next run: tomorrow at 4:00 AM $LOCAL_TZ"
    fi
    
    # Check every 60 seconds (more efficient than 30s)
    sleep 60
  done
) &

# Start the notification loop in the background.
#
# Three jobs share it: event reminders, the preparedness refresh digest, and
# shopping list additions. Reminders need minute resolution, so they cannot
# ride along with the 4:00 AM generation job above — a reminder that fires at
# 4 AM is not a reminder — and the shopping settle window can only expire
# between passes. The API runs all three opportunistically (see
# notifications.py and shopping_notifications.py), which is what makes them
# work for a dev-served instance; this loop is what makes them reliable in
# production, where the browser may not be open.
(
  echo "Starting notification loop (checks every 60 seconds)"
  while true; do
    python -m rally.notifications || echo "$(date): Notification check failed"
    sleep 60
  done
) &

# Start the web server in foreground
#
# --timeout-keep-alive 75: uvicorn's default closes an idle connection after
# 5 seconds. A browser that sends a save on that connection as it closes
# loses the request on the wire: the server never sees it, and the page says
# "Failed to save item". Safari does not resend it. Safari's engine closes its
# own idle connections after about 30 seconds (measured), so at 75 it closes
# first and never sends on a dying connection. Chromium holds them for
# minutes, but resent every request it lost this way when tested.
# static/network_retry.js covers other network drops, except on a POST.
echo "Starting FastAPI server on port 8000..."
exec uvicorn rally.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
