"""One-time: log in with your YouTube channel's Google account and store the credentials
directly as GitHub repository secrets (nothing secret is printed).

    pip install -r requirements-setup.txt
    python scripts/get_refresh_token.py path/to/client_secret.json

Needs the GitHub CLI (`gh`) logged in. Use --print to show the values instead.
"""
import subprocess
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

if len(sys.argv) < 2:
    sys.exit("Usage: python scripts/get_refresh_token.py path/to/client_secret.json [--print]")

print("Opening your browser – sign in with the Google account that owns the YouTube channel…", flush=True)
flow = InstalledAppFlow.from_client_secrets_file(sys.argv[1], ["https://www.googleapis.com/auth/youtube"])
creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
if not creds.refresh_token:
    sys.exit("Google returned no refresh token – remove the app's access at myaccount.google.com/permissions and retry.")

values = {"YT_CLIENT_ID": creds.client_id, "YT_CLIENT_SECRET": creds.client_secret, "YT_REFRESH_TOKEN": creds.refresh_token}

if "--print" in sys.argv:
    for k, v in values.items():
        print(f"{k} = {v}")
    sys.exit(0)

for name, value in values.items():
    # value goes in on stdin, so it never appears in the process list or terminal
    subprocess.run(["gh", "secret", "set", name], input=value, text=True, check=True)
    print(f"✓ saved GitHub secret {name}")
print("\nDone. You can now delete the downloaded client_secret JSON file.")
