import re
import time
import pandas as pd
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from datetime import datetime
from snscrape.modules.twitter import TwitterTweetScraper

# ---------------- CONFIG ----------------
SHEET_KEY = "10-D-V4INFvWTweGnig8nwi4AYwXYQ07ve7mZU3ekhOE"
SERVICE_ACCOUNT_FILE = "service_account.json"
# allow either underscore or space around 'to' to be a bit forgiving
WEEK_SHEET_REGEX = r"^\d{4}-\d{2}-\d{2}[_ ]to[_ ]\d{4}-\d{2}-\d{2}$"
RATE_LIMIT_SLEEP = 1.0
OUTPUT_COMBINED_CSV = "all_weeks_combined.csv"
# canonical headers we will use in the sheet (these exact strings will be written back)
CANONICAL_HEADERS = [
    "Creator", "Tweet url", "Likes", "Replies", "Retweets",
    "Engagement score", "Post date", "Impressions", "Check date", "Week name"
]
# ----------------------------------------

def open_sheet():
    scope = ["https://spreadsheets.google.com/feeds",
             "https://www.googleapis.com/auth/drive"]
    creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_FILE, scope)
    client = gspread.authorize(creds)
    return client.open_by_key(SHEET_KEY)

def get_weekly_tabs(spreadsheet):
    pattern = re.compile(WEEK_SHEET_REGEX, flags=re.IGNORECASE)
    tabs = [ws.title for ws in spreadsheet.worksheets() if pattern.match(ws.title)]
    print(f"DEBUG: Found weekly tabs: {tabs}")
    return tabs

def normalize_header(h):
    """Lower & strip header to a key for mapping"""
    return str(h).strip().lower()

def map_headers_to_canonical(headers):
    """
    Create a mapping from sheet header -> canonical header.
    We accept small variations (case, extra spaces).
    """
    mapping = {}
    # normalization dictionary: normalized forms -> canonical
    normalized_to_canonical = {
        "creator": "Creator",
        "tweet url": "Tweet url",
        "tweeturl": "Tweet url",
        "tweet_url": "Tweet url",
        "likes": "Likes",
        "like": "Likes",
        "replies": "Replies",
        "reply": "Replies",
        "retweets": "Retweets",
        "retweet": "Retweets",
        "engagement score": "Engagement score",
        "engagement": "Engagement score",
        "post date": "Post date",
        "postdate": "Post date",
        "date": "Post date",
        "impressions": "Impressions",
        "views": "Impressions",
        "check date": "Check date",
        "checkdate": "Check date",
        "checked": "Check date"
    }
    for h in headers:
        key = normalize_header(h)
        # try direct matches or slight variants
        if key in normalized_to_canonical:
            mapping[h] = normalized_to_canonical[key]
        else:
            # fallback: try remove punctuation and spaces
            k2 = re.sub(r"[\W_]+", "", key)
            if k2 in normalized_to_canonical:
                mapping[h] = normalized_to_canonical[k2]
            else:
                # unknown header -> keep original (will be added as-is)
                mapping[h] = h
    return mapping

def sheet_to_df(ws):
    """Read a worksheet and return a DataFrame with canonical headers."""
    records = ws.get_all_records()
    if not records:
        # empty sheet -> empty dataframe with canonical columns
        return pd.DataFrame(columns=CANONICAL_HEADERS)

    df = pd.DataFrame(records)

    # map sheet headers to canonical ones where possible
    header_map = map_headers_to_canonical(df.columns.tolist())
    # rename columns in df using the mapping
    df = df.rename(columns=header_map)

    # create missing canonical columns
    for c in CANONICAL_HEADERS:
        if c not in df.columns:
            df[c] = ""

    # ensure we have canonical order + Week name appended later
    df = df[CANONICAL_HEADERS]
    return df

def df_to_sheet(ws, df):
    """Write DataFrame to sheet using canonical headers order."""
    # Ensure columns are in canonical order (some may not exist in df)
    cols = [c for c in CANONICAL_HEADERS if c in df.columns]
    values = [cols] + df[cols].fillna("").astype(str).values.tolist()
    ws.clear()
    ws.update(values)

def parse_tweet_id(url_or_id):
    """Extract numeric tweet ID from a tweet URL or accept raw id."""
    if pd.isna(url_or_id) or str(url_or_id).strip() == "":
        return None
    s = str(url_or_id).strip()
    m = re.search(r"status/(\d+)", s)
    if m:
        return m.group(1)
    if s.isdigit():
        return s
    return None

def fetch_tweet_metrics(tweet_id):
    """Return dict of metrics or None. Do not coerce missing -> 0 here."""
    try:
        scraper = TwitterTweetScraper(tweet_id)
        for tweet in scraper.get_items():
            # Print debug about attributes available (comment out later)
            # print("DEBUG tweet attrs:", tweet)
            likes = getattr(tweet, "likeCount", None) or getattr(tweet, "likes", None)
            replies = getattr(tweet, "replyCount", None) or getattr(tweet, "replies", None)
            retweets = getattr(tweet, "retweetCount", None) or getattr(tweet, "retweets", None)
            post_date = getattr(tweet, "date", None)
            return {
                "Likes": int(likes) if likes is not None else None,
                "Replies": int(replies) if replies is not None else None,
                "Retweets": int(retweets) if retweets is not None else None,
                "Post date": post_date.strftime("%Y-%m-%d %H:%M:%S") if post_date is not None else None,
            }
    except Exception as e:
        print(f"Error scraping {tweet_id}: {e}")
    return None

def safe_to_int(x):
    try:
        return int(x)
    except:
        return 0

def main():
    sh = open_sheet()
    week_tabs = get_weekly_tabs(sh)
    if not week_tabs:
        print("No weekly tabs found. Make sure your tab names match YYYY-MM-DD_to_YYYY-MM-DD (underscore or space around 'to' is accepted).")
        return

    combined_rows = []
    for tab in week_tabs:
        print(f"\n--- Processing tab: {tab} ---")
        ws = sh.worksheet(tab)
        df = sheet_to_df(ws)
        print(f"DEBUG: initial columns after normalization: {df.columns.tolist()}")
        df["Week name"] = tab

        rows_processed = 0
        for idx, row in df.iterrows():
            tweet_url = row.get("Tweet url")
            tweet_id = parse_tweet_id(tweet_url)
            if not tweet_id:
                # nothing to scrape for this row
                continue

            rows_processed += 1
            print(f" Row {idx}: tweet_id={tweet_id}")

            # determine if any of the 3 metrics are missing/blank -> then fetch
            likes_missing = row.get("Likes") in (None, "", 0)  # consider 0 as possibly missing if originally blank
            replies_missing = row.get("Replies") in (None, "", 0)
            retweets_missing = row.get("Retweets") in (None, "", 0)

            # If at least one metric missing, fetch (you can change logic if you want always refresh)
            if not (likes_missing or replies_missing or retweets_missing):
                print("  -> metrics already present, skipping fetch.")
                continue

            data = fetch_tweet_metrics(tweet_id)
            if data is None:
                print(f"  ⚠️ Could not fetch data for tweet {tweet_id}")
            else:
                # Only update fields if data contains non-None values (prevents shifting values)
                if data.get("Likes") is not None:
                    df.at[idx, "Likes"] = data["Likes"]
                if data.get("Replies") is not None:
                    df.at[idx, "Replies"] = data["Replies"]
                if data.get("Retweets") is not None:
                    df.at[idx, "Retweets"] = data["Retweets"]
                if data.get("Post date"):
                    df.at[idx, "Post date"] = data["Post date"]

                # compute engagement only from available numeric columns
                like_val = safe_to_int(df.at[idx, "Likes"])
                reply_val = safe_to_int(df.at[idx, "Replies"])
                retweet_val = safe_to_int(df.at[idx, "Retweets"])
                df.at[idx, "Engagement score"] = like_val + reply_val + retweet_val

                # update check date
                df.at[idx, "Check date"] = datetime.utcnow().strftime("%Y-%m-%d")
                print(f"  ✅ Fetched: Likes={df.at[idx,'Likes']} Replies={df.at[idx,'Replies']} Retweets={df.at[idx,'Retweets']}")

            time.sleep(RATE_LIMIT_SLEEP)

        print(f"Processed {rows_processed} rows (with Tweet urls) in tab {tab}. Writing back...")
        df_to_sheet(ws, df)
        print(f"  -> Written back to tab: {tab}")

        combined_rows.append(df)

    # create combined CSV
    if combined_rows:
        combined_df = pd.concat(combined_rows, ignore_index=True, sort=False)
        # ensure numeric types for metrics
        for col in ["Likes","Replies","Retweets","Engagement score","Impressions"]:
            if col in combined_df.columns:
                combined_df[col] = pd.to_numeric(combined_df[col], errors="coerce").fillna(0).astype(int)
        combined_df.to_csv(OUTPUT_COMBINED_CSV, index=False)
        print(f"\nCombined CSV saved to {OUTPUT_COMBINED_CSV}")
    else:
        print("No data to combine.")

if __name__ == "__main__":
    main()

# === QUICK TEST (optional) ===
# If you want to test just one tweet locally before running on the whole sheet,
# uncomment and run the block below (replace TWEET_ID with a known tweet id):
#
# if False:
#     print("Quick snscrape test")
#     data = fetch_tweet_metrics("1630000000000000000")
#     print("Test result:", data)
