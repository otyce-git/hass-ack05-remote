# Debugging Source Selection Errors (Keys 8-10)

Your remote is reporting **HTTP 500 errors** when trying to select sources. This guide will help us identify the root cause.

## What's happening

- Keys 8, 9, 10 are detecting presses correctly (short/long)
- The Home Assistant API is rejecting the source selection with a 500 error
- This could be due to:
  1. **Wrong source names** — Config has 'tv', 'optic', 'analog', 'coaxial', 'wifi', 'bluetooth' but HA expects different names
  2. **Missing integration** — hass-kef-connector not installed in HA
  3. **Service not available** — KEF LSX II doesn't support media_player.select_source

## Step 1: Run the diagnostic script

The enhanced container now has better error logging. Run this from your dev machine:

```bash
cd /Users/otyce/src/repos/playground/xppen
python3 scripts/diagnose_ha_sources.py
```

This will:
- Test connection to your HA instance
- Query media_player.lsx and show available sources
- Test the select_source service
- Suggest fixes based on findings

## Step 2: Check container logs

The container also logs more details now. Watch for these when pressing keys 8-10:

```bash
docker compose logs -f
```

Look for lines like:
```
Entity state: media_player.lsx current_source=..., available=[...]
Source '...' not available for ...
```

## Expected outcomes & fixes

### ✓ If diagnostic says "Service working"
**Problem:** Wrong source names in config
**Fix:** Update `src/ha_config.json` with the actual source names shown:
```json
"8": {
  "action": "select_source",
  "short_source": "tv",      // ← These values
  "long_source": "optic",    // ← must match HA
  "description": "HDMI (short) / Optical (long)"
}
```

### ✗ If diagnostic says "No source_list attribute"
**Problem:** KEF LSX integration not properly installed
**Fix:**
1. Open HA: Settings > Devices & Services
2. Click "Create Automation" button (bottom right)
3. Search for "KEF"
4. Install "KEF" integration
5. Configure with IP address: 192.168.1.105
6. Restart HA
7. Rebuild container: `docker compose build --no-cache && docker compose down && docker compose up -d`

### ✗ If diagnostic says "500 Internal Server Error"
**Problem:** Service call format issue or integration error
**Fix:**
1. Check HA logs: Settings > System > Logs
2. Search for errors mentioning "select_source" or "500"
3. Look for pattern - do other media_player services work?
4. Test manually in HA Developer Tools > Services:
   - Domain: `media_player`
   - Service: `select_source`
   - Entity: `media_player.lsx`
   - Source: `tv` (or another from list)
   - Call service and check if it works

## Step 3: If still stuck

After running the diagnostic and checking the container logs, please share:

1. **Output from diagnostic script** — Shows what sources are available
2. **Container logs when pressing KEY 8** — Shows error details
3. **What you see in HA** — Can you manually select sources in the UI?

This will tell us whether the problem is:
- Configuration (wrong names) → Easy fix
- Integration missing → Setup fix
- Service unsupported → Alternative approach needed

---

**Next**: Run the diagnostic script and let me know what it reports!
