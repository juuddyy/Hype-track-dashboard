# test_gspread.py
import json
import gspread
from oauth2client.service_account import ServiceAccountCredentials

SERVICE_ACCOUNT_JSON = r"service_account.json"   # full path if needed
TEST_KEY = "10-D-V4INFvWTweGnig8nwi4AYwXYQ07ve7mZU3ekhOE"  # your sheet id

with open(SERVICE_ACCOUNT_JSON, 'r') as f:
    j = json.load(f)
print("Service account email:", j.get("client_email"))

scope = ['https://spreadsheets.google.com/feeds','https://www.googleapis.com/auth/drive']
creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_JSON, scope)
gc = gspread.authorize(creds)

print("\nSpreadsheets visible to the service account (first 50):")
for i, ss in enumerate(gc.openall()[:50], start=1):
    print(i, ss.title, ss.id)

# Try open_by_key
try:
    sh = gc.open_by_key(TEST_KEY)
    print("\nopen_by_key succeeded. Title:", sh.title)
except Exception as e:
    print("\nopen_by_key failed:", type(e), e)
 