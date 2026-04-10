"""
tools/zoho_auth.py – Interactive Zoho OAuth2 setup helper.

Run this once to obtain a refresh token for a Zoho Books organisation.

Usage:
    python tools/zoho_auth.py

It will:
  1. Ask for your Client ID and Client Secret (from api-console.zoho.in)
  2. Open a browser to the Zoho OAuth consent page
  3. Accept the redirect URL and exchange the code for tokens
  4. Print the refresh token to paste into your env file
"""

import sys
import os
import urllib.parse
import webbrowser

# Add the project root to sys.path so we can import config
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests

ZOHO_AUTH_URL  = "https://accounts.zoho.in/oauth/v2/auth"
ZOHO_TOKEN_URL = "https://accounts.zoho.in/oauth/v2/token"
REDIRECT_URI   = "https://www.zoho.com/books"   # or your own redirect URI

SCOPES = (
    "ZohoBooks.purchasebills.READ,"
    "ZohoBooks.vendorcredits.READ,"
    "ZohoBooks.contacts.READ,"
    "ZohoBooks.settings.READ,"
    "ZohoBooks.organizations.READ"
)


def main():
    print("=" * 60)
    print("  Zoho Books OAuth2 Setup Helper")
    print("=" * 60)
    print()
    print("You need a Zoho API Console app (Self Client) at:")
    print("  https://api-console.zoho.in")
    print()

    client_id     = input("Client ID     : ").strip()
    client_secret = input("Client Secret : ").strip()
    redirect_uri  = input(f"Redirect URI  [{REDIRECT_URI}]: ").strip() or REDIRECT_URI

    params = {
        "scope":         SCOPES,
        "client_id":     client_id,
        "response_type": "code",
        "access_type":   "offline",
        "redirect_uri":  redirect_uri,
        "prompt":        "consent",
    }
    auth_url = f"{ZOHO_AUTH_URL}?{urllib.parse.urlencode(params)}"

    print()
    print("Opening browser for OAuth consent…")
    print("If it doesn't open, visit:")
    print(f"  {auth_url}")
    webbrowser.open(auth_url)

    print()
    print("After authorising, Zoho will redirect to your redirect URI with a 'code' parameter.")
    auth_code = input("Paste the 'code' value here: ").strip()

    print()
    print("Exchanging code for tokens…")
    resp = requests.post(ZOHO_TOKEN_URL, params={
        "grant_type":    "authorization_code",
        "client_id":     client_id,
        "client_secret": client_secret,
        "redirect_uri":  redirect_uri,
        "code":          auth_code,
    })

    if not resp.ok:
        print(f"Error: {resp.status_code} – {resp.text}")
        sys.exit(1)

    data = resp.json()
    if "error" in data:
        print(f"OAuth error: {data}")
        sys.exit(1)

    print()
    print("=" * 60)
    print("SUCCESS! Add these to your env file:")
    print("=" * 60)
    print(f"ZOHO_CLIENT_ID={client_id}")
    print(f"ZOHO_CLIENT_SECRET={client_secret}")
    print(f"ZOHO_REFRESH_TOKEN={data.get('refresh_token', '')}")
    print()
    print("(Access token – valid ~1 hr, auto-refreshed by the app:)")
    print(f"  access_token = {data.get('access_token', '')[:40]}…")
    print()


if __name__ == "__main__":
    main()
