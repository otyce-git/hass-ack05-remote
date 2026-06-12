#!/usr/bin/env python3
"""
Diagnostic tool for Home Assistant media player source configuration.

Run this to check:
- What sources are available on media_player.lsx
- If select_source service works
- What source names HA actually expects
"""

import requests
import json
import sys
import os
from pathlib import Path

# Try to load from .env
try:
    from dotenv import load_dotenv
    env_path = Path(__file__).parent.parent / ".env"
    load_dotenv(env_path)
except ImportError:
    pass

HA_HOST = os.getenv("HA_HOST", "192.168.1.105")
HA_PORT = os.getenv("HA_PORT", "8123")
HA_TOKEN = os.getenv("HA_TOKEN")

if not HA_TOKEN:
    print("ERROR: HA_TOKEN not set in .env file")
    sys.exit(1)

BASE_URL = f"http://{HA_HOST}:{HA_PORT}"
HEADERS = {"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"}

def test_connection():
    """Test basic HA connectivity."""
    print("[1/5] Testing Home Assistant connection...")
    try:
        r = requests.get(f"{BASE_URL}/api/", headers=HEADERS, timeout=5)
        if r.status_code == 200:
            print("  ✓ Connected to Home Assistant")
            return True
        else:
            print(f"  ✗ Connection failed: {r.status_code}")
            return False
    except Exception as e:
        print(f"  ✗ Connection error: {e}")
        return False

def get_entity_state():
    """Get media_player.lsx state and attributes."""
    print("\n[2/5] Querying media_player.lsx...")
    try:
        r = requests.get(
            f"{BASE_URL}/api/states/media_player.lsx",
            headers=HEADERS,
            timeout=5
        )
        if r.status_code == 200:
            state = r.json()
            print("  ✓ Entity found")
            
            attrs = state.get("attributes", {})
            print(f"\n  State: {state['state']}")
            print(f"  Current source: {attrs.get('source', 'N/A')}")
            
            sources = attrs.get("source_list", [])
            if sources:
                print(f"  Available sources ({len(sources)}):")
                for src in sources:
                    print(f"    - {src}")
            else:
                print("  ⚠ No source_list attribute found!")
            
            # Check for volume_level
            if 'volume_level' in attrs:
                print(f"  Volume level: {attrs['volume_level']}")
            
            return state
        else:
            print(f"  ✗ Entity not found: {r.status_code}")
            return None
    except Exception as e:
        print(f"  ✗ Error: {e}")
        return None

def test_service_call(source_name):
    """Test if select_source service works."""
    print(f"\n[3/5] Testing select_source service with '{source_name}'...")
    try:
        data = {
            "entity_id": "media_player.lsx",
            "source": source_name
        }
        r = requests.post(
            f"{BASE_URL}/api/services/media_player/select_source",
            headers=HEADERS,
            json=data,
            timeout=5
        )
        
        if r.status_code == 200:
            print(f"  ✓ Service call successful (200 OK)")
            return True
        elif r.status_code == 500:
            print(f"  ✗ Service returned 500 error")
            print(f"    Response: {r.text[:200]}")
            return False
        else:
            print(f"  ✗ Service returned {r.status_code}")
            print(f"    Response: {r.text[:200]}")
            return False
    except Exception as e:
        print(f"  ✗ Error: {e}")
        return False

def check_integrations():
    """List media player integrations."""
    print("\n[4/5] Checking for media_player integrations...")
    try:
        r = requests.get(
            f"{BASE_URL}/api/config",
            headers=HEADERS,
            timeout=5
        )
        if r.status_code == 200:
            config = r.json()
            # Show some useful info
            print(f"  HA Version: {config.get('version', 'unknown')}")
            # List all entity prefixes (rough check)
            print("  ✓ Config accessible")
        else:
            print(f"  ✗ Could not access config: {r.status_code}")
    except Exception as e:
        print(f"  ✗ Error: {e}")

def diagnose():
    """Run full diagnostic."""
    print("\n" + "=" * 70)
    print("Home Assistant Source Selection Diagnostic Tool")
    print("=" * 70)
    
    if not test_connection():
        print("\n❌ Cannot connect to Home Assistant. Check:")
        print("  - HA_HOST and HA_PORT in .env")
        print("  - HA_TOKEN is valid")
        print("  - Network connectivity to HA")
        return False
    
    state = get_entity_state()
    if not state:
        print("\n❌ media_player.lsx not found. Check:")
        print("  - Entity ID is correct")
        print("  - KEF LSX integration is installed")
        print("  - Device is online in HA")
        return False
    
    sources = state.get("attributes", {}).get("source_list", [])
    
    print("\n[5/5] Testing source selection...")
    
    if not sources:
        print("  ⚠ No sources available - integration may not be installed")
        print("\nTo fix: Install hass-kef-connector integration:")
        print("  1. Settings > Devices & Services > Create Automation")
        print("  2. Search for 'KEF'")
        print("  3. Install 'KEF' integration")
        print("  4. Configure with IP address of LSX speaker")
        return False
    
    # Test with first available source
    test_source = sources[0]
    success = test_service_call(test_source)
    
    print("\n" + "=" * 70)
    print("DIAGNOSIS RESULTS")
    print("=" * 70)
    
    if success:
        print("\n✅ Source selection IS working!")
        print("\nThe issue might be:")
        print("  - Wrong source names in ha_config.json")
        print("  - Check against available sources listed above")
        print("\nUpdate ha_config.json with correct source names:")
        for src in sources:
            print(f"  Available: '{src}'")
        
        print("\nThen rebuild Docker:")
        print("  docker compose build --no-cache")
        print("  docker compose down && docker compose up -d")
        return True
    else:
        print("\n❌ Source selection NOT working")
        print("\nPossible causes:")
        print("  1. select_source service not available (check integration)")
        print("  2. Media player doesn't support it")
        print("  3. Invalid source name")
        print("\nTry these steps:")
        print("  1. Check HA logs: Settings > System > Logs")
        print("  2. Search for error message '500' or 'select_source'")
        print("  3. Reinstall KEF integration")
        print("  4. Restart Home Assistant")
        return False

if __name__ == "__main__":
    try:
        success = diagnose()
        sys.exit(0 if success else 1)
    except KeyboardInterrupt:
        print("\n\nAborted.")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
