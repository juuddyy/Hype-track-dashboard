"""
sheets_to_reports.py
Reads a Google Spreadsheet (all worksheets or a single 'AllPosts' tab),
groups by the manual 'week_name' you fill in, produces:
 - CSV outputs (week_summary, creator_week_summary, top_individual_posts)
 - Interactive Plotly HTML charts saved to output/

Requirements:
  pip install pandas gspread oauth2client gspread-dataframe plotly

Setup:
 - Create a Google Cloud service account, enable Sheets API, download JSON key as service_account.json.
 - Share your spreadsheet with the service account email (Editor).
 - Update SERVICE_ACCOUNT_JSON and SPREADSHEET_NAME below.
"""

import os
import re
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from gspread_dataframe import get_as_dataframe

# ---------- CONFIG ----------
SERVICE_ACCOUNT_JSON = "service_account.json"   # path to your service account JSON
SPREADSHEET_KEY = "10-D-V4INFvWTweGnig8nwi4AYwXYQ07ve7mZU3ekhOE" # or use spreadsheet ID
READ_ALL_SHEETS = True   # True to read all tabs; False to read single sheet named 'AllPosts'
ALLPOSTS_TAB_NAME = "AllPosts"  # used if READ_ALL_SHEETS is False
OUTPUT_DIR = "output"
# ----------------------------

os.makedirs(OUTPUT_DIR, exist_ok=True)

# ---------- Helpers ----------
def try_parse_week_start_from_weekname(weekname):
    """Extract first yyyy-mm-dd found in the week_name string, return pd.Timestamp or None"""
    if not isinstance(weekname, str):
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", weekname)
    if m:
        return pd.to_datetime(m.group(1), format="%Y-%m-%d", errors='coerce')
    return None

# ---------- Load data from Google Sheets ----------
scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_JSON, scope)
gc = gspread.authorize(creds)
sh = gc.open_by_key(SPREADSHEET_KEY)


dfs = []
if READ_ALL_SHEETS:
    for ws in sh.worksheets():
        tmp = get_as_dataframe(ws, evaluate_formulas=True, usecols=None).dropna(how='all')
        if tmp.shape[0] > 0:
            tmp['source_sheet'] = ws.title
            dfs.append(tmp)
else:
    ws = sh.worksheet(ALLPOSTS_TAB_NAME)
    tmp = get_as_dataframe(ws, evaluate_formulas=True, usecols=None).dropna(how='all')
    tmp['source_sheet'] = ALLPOSTS_TAB_NAME
    dfs.append(tmp)

if not dfs:
    raise SystemExit("No data found in the spreadsheet. Ensure sheets contain rows and are shared with the service account.")

df = pd.concat(dfs, ignore_index=True)

# Normalize column names
df.columns = [c.strip().lower().replace(' ', '_') for c in df.columns]

# Ensure required columns exist; create if missing
req_cols = ['creator','tweet_url','likes','replies','retweets','engagement_score','post_date','impressions','check_date','week_name']
for col in req_cols:
    if col not in df.columns:
        df[col] = pd.NA

# Clean types
df['post_date'] = pd.to_datetime(df['post_date'], errors='coerce')
def normalize_numeric_series(s):
    # if it's not a Series (safety)
    if not isinstance(s, pd.Series):
        s = pd.Series(s)

    # If the series contains lists/tuples as items, extract the first element
    if s.apply(lambda x: isinstance(x, (list, tuple))).any():
        s = s.apply(lambda x: x[0] if isinstance(x, (list, tuple)) and len(x) > 0 else x)

    # Convert purely-empty strings to NaN
    s = s.replace(r'^\s*$', pd.NA, regex=True)

    # Coerce to numeric; this handles strings like "10", " 5", etc.
    # errors='coerce' will set invalid parsings to NaN
    s_numeric = pd.to_numeric(s, errors='coerce')

    # Replace NaN with 0 and cast to int safely
    s_final = s_numeric.fillna(0).astype(int)

    return s_final

# Use the normalizer
for col in ['likes','replies','retweets','engagement_score','impressions']:
    if col in df.columns:
        try:
            df[col] = normalize_numeric_series(df[col])
        except Exception as e:
            print(f"Warning: column {col} had issues; applying fallback. Error: {e}")
            # fallback: coerce elementwise
            df[col] = df[col].apply(lambda x: pd.to_numeric(x, errors='coerce') if not pd.isna(x) else 0).fillna(0).astype(int)
    else:
        df[col] = 0

# Drop exact duplicate tweet_url rows if any
if 'tweet_url' in df.columns:
    df = df.drop_duplicates(subset=['tweet_url'], keep='last')

# If engagement_score is all zeros, compute fallback
if df['engagement_score'].sum() == 0:
    df['engagement_score'] = df['likes'] + df['replies'] + df['retweets']

# Trim strings
df['week_name'] = df['week_name'].astype(str).str.strip()
df['creator'] = df['creator'].astype(str).str.strip()

# ---------- Derive week_start for ordering ----------
# Derive week_start and week_end directly from literal text in week_name
def extract_week_dates(weekname):
    """Extract yyyy-mm-dd_to_yyyy-mm-dd from weekname."""
    if not isinstance(weekname, str):
        return None, None
    m = re.match(r"(\d{4}-\d{2}-\d{2})_to_(\d{4}-\d{2}-\d{2})", weekname.strip())
    if m:
        start, end = m.groups()
        return pd.to_datetime(start), pd.to_datetime(end)
    return None, None

df[['week_start', 'week_end']] = df['week_name'].apply(
    lambda w: pd.Series(extract_week_dates(w))
)


# ---------- Aggregations ----------
week_summary = df.groupby('week_name').agg(
    week_start = ('week_start', 'min'),
    num_contents = ('tweet_url', 'count'),
    total_engagement = ('engagement_score', 'sum'),
    avg_engagement = ('engagement_score', 'mean')
).reset_index().sort_values('week_start')

creator_week = df.groupby(['week_name','creator']).agg(
    week_start = ('week_start','min'),
    posts = ('tweet_url','count'),
    sum_engagement = ('engagement_score','sum'),
    max_engagement = ('engagement_score','max'),
    avg_engagement = ('engagement_score','mean')
).reset_index().sort_values(['week_start','sum_engagement'], ascending=[True, False])

top_posts = df.sort_values('engagement_score', ascending=False)[[
    'week_name','creator','tweet_url','engagement_score','post_date'
]].reset_index(drop=True)

# ---------- Save CSV outputs ----------
week_summary.to_csv(os.path.join(OUTPUT_DIR, 'week_summary.csv'), index=False)
creator_week.to_csv(os.path.join(OUTPUT_DIR, 'creator_week_summary.csv'), index=False)
top_posts.to_csv(os.path.join(OUTPUT_DIR, 'top_individual_posts.csv'), index=False)

# ---------- Charts with Plotly ----------
# 1) Week -> num_contents (bar)
fig1 = px.bar(week_summary, x='week_name', y='num_contents', title='Week → Number of Posts')
fig1.update_layout(xaxis_title='Week', yaxis_title='Number of Posts', xaxis_tickangle=-45)
fig1.write_html(os.path.join(OUTPUT_DIR, 'week_num_contents.html'), include_plotlyjs='cdn')

# 2) Week -> total_engagement (bar)
fig2 = px.bar(week_summary, x='week_name', y='total_engagement', title='Week → Total Engagement')
fig2.update_layout(xaxis_title='Week', yaxis_title='Total Engagement', xaxis_tickangle=-45)
fig2.write_html(os.path.join(OUTPUT_DIR, 'week_total_engagement.html'), include_plotlyjs='cdn')

# 3) Combined: num_contents bar + avg_engagement per post line
fig3 = go.Figure()
fig3.add_trace(go.Bar(x=week_summary['week_name'], y=week_summary['num_contents'], name='Num Posts'))
fig3.add_trace(go.Scatter(x=week_summary['week_name'], y=week_summary['avg_engagement'], name='Avg Engagement per Post', yaxis='y2', mode='lines+markers'))
fig3.update_layout(
    title='Posts and Avg Engagement per Post by Week',
    xaxis_tickangle=-45,
    yaxis=dict(title='Number of Posts'),
    yaxis2=dict(title='Avg Engagement', overlaying='y', side='right')
)
fig3.write_html(os.path.join(OUTPUT_DIR, 'combined_week.html'), include_plotlyjs='cdn')

# ---------- Top individual posts (include impressions) ----------
# Sort by engagement_score desc, then impressions desc as tiebreaker
top_posts = df.sort_values(['engagement_score', 'impressions'], ascending=[False, False])[
    ['week_name', 'creator', 'tweet_url', 'engagement_score', 'impressions', 'post_date']
].reset_index(drop=True)

# ---------- Save CSV outputs (updated) ----------
week_summary.to_csv(os.path.join(OUTPUT_DIR, 'week_summary.csv'), index=False)
creator_week.to_csv(os.path.join(OUTPUT_DIR, 'creator_week_summary.csv'), index=False)
top_posts.to_csv(os.path.join(OUTPUT_DIR, 'top_individual_posts.csv'), index=False)

# ---------- Print summary previews (updated) ----------
print("Wrote CSVs and HTML charts to:", OUTPUT_DIR)
print("\nWeek summary preview:")
print(week_summary.head(10).to_string(index=False))
print("\nCreator-week preview:")
print(creator_week.head(10).to_string(index=False))
print("\nTop posts preview (engagement, impressions):")
print(top_posts.head(10).to_string(index=False))
# -------------------- VISUALIZATION BLOCK (paste at bottom) --------------------
import math
from pathlib import Path
OUT = Path(OUTPUT_DIR)

def beautify_fig(fig, title):
    fig.update_layout(
        title=title,
        title_x=0.5,
        title_font=dict(size=20, family="Arial, sans-serif", color="#222"),
        plot_bgcolor="#fbfbfb",
        paper_bgcolor="#ffffff",
        font=dict(family="Arial, sans-serif", size=12, color="#111"),
        hovermode="x unified",
        margin=dict(l=50, r=50, t=80, b=50)
    )
    fig.update_xaxes(showgrid=False, tickangle=-45, automargin=True)
    fig.update_yaxes(showgrid=True, gridcolor="#f0f0f0")
    return fig

# Safeguard: ensure necessary columns exist
for col in ['impressions','engagement_score','tweet_url','creator','week_name','post_date']:
    if col not in df.columns:
        df[col] = pd.NA

# Prepare derived frames if missing
if 'week_summary' not in globals():
    week_summary = df.groupby('week_name').agg(
        week_start=('week_start','min') if 'week_start' in df.columns else ('post_date','min'),
        num_contents=('tweet_url','count'),
        total_engagement=('engagement_score','sum'),
        avg_engagement=('engagement_score','mean')
    ).reset_index().sort_values('week_start')

if 'creator_week' not in globals():
    creator_week = df.groupby(['week_name','creator']).agg(
        week_start=('week_start','min') if 'week_start' in df.columns else ('post_date','min'),
        posts=('tweet_url','count'),
        sum_engagement=('engagement_score','sum'),
        max_engagement=('engagement_score','max'),
        avg_engagement=('engagement_score','mean')
    ).reset_index()

# 1) Week -> Number of Posts (bar)
fig_week_posts = px.bar(week_summary, x='week_name', y='num_contents', labels={'week_name':'Week','num_contents':'# Posts'})
fig_week_posts = beautify_fig(fig_week_posts, "Weekly Number of Posts")
fig_week_posts.write_html(OUT/"week_num_contents.html", include_plotlyjs='cdn')

# 2) Week -> Total Engagement (bar)
fig_week_eng = px.bar(week_summary, x='week_name', y='total_engagement', labels={'total_engagement':'Total Engagement'})
fig_week_eng = beautify_fig(fig_week_eng, "Total Engagement per Week")
fig_week_eng.write_html(OUT/"week_total_engagement.html", include_plotlyjs='cdn')

# 3) Combined: Num posts (bar) + Avg engagement (line)
fig_comb = go.Figure()
fig_comb.add_trace(go.Bar(x=week_summary['week_name'], y=week_summary['num_contents'], name='Num Posts'))
fig_comb.add_trace(go.Scatter(x=week_summary['week_name'], y=week_summary['avg_engagement'],
                             name='Avg Engagement per Post', yaxis='y2', mode='lines+markers'))
fig_comb.update_layout(
    title="Posts and Avg Engagement per Post by Week",
    title_x=0.5,
    xaxis_tickangle=-45,
    yaxis=dict(title='Number of Posts'),
    yaxis2=dict(title='Avg Engagement', overlaying='y', side='right'),
    plot_bgcolor="#fbfbfb", paper_bgcolor="#fff", font=dict(family="Arial, sans-serif"))
fig_comb.write_html(OUT/"combined_week.html", include_plotlyjs='cdn')

# 4) Top Creators (All Time by sum_engagement)
top_creators = creator_week.groupby('creator')['sum_engagement'].sum().reset_index().sort_values('sum_engagement', ascending=False)
fig_top_creators = px.bar(top_creators.head(20), x='creator', y='sum_engagement', labels={'sum_engagement':'Total Engagement'})
fig_top_creators = beautify_fig(fig_top_creators, "Top Creators (All Time by Total Engagement)")
fig_top_creators.write_html(OUT/"top_creators_alltime.html", include_plotlyjs='cdn')


# 6) Top Creators by Average Engagement (consistency)
avg_engagement_rank = creator_week.groupby('creator')['avg_engagement'].mean().reset_index().sort_values('avg_engagement', ascending=False)
fig_avg_rank = px.bar(avg_engagement_rank.head(20), x='creator', y='avg_engagement', labels={'avg_engagement':'Avg Engagement'})
fig_avg_rank = beautify_fig(fig_avg_rank, "Top Creators by Average Engagement")
fig_avg_rank.write_html(OUT/"top_avg_engagement.html", include_plotlyjs='cdn')

# 7) Top Posts by Impressions (bar, hover shows engagement)
top_by_impr = df.sort_values('impressions', ascending=False).head(50)
fig_top_impr = px.bar(top_by_impr, x='creator', y='impressions',
                      hover_data=['tweet_url','engagement_score','post_date'],
                      labels={'impressions':'Impressions'})
fig_top_impr = beautify_fig(fig_top_impr, "Top Posts by Impressions (hover for engagement & url)")
fig_top_impr.write_html(OUT/"top_posts_by_impressions.html", include_plotlyjs='cdn')

# 8) Engagement breakdown (pie of likes, replies, retweets)
# Sum these across dataset (if missing columns, default to zero)
likes = int(df['likes'].sum()) if 'likes' in df.columns else 0
replies = int(df['replies'].sum()) if 'replies' in df.columns else 0
retweets = int(df['retweets'].sum()) if 'retweets' in df.columns else 0
eng_types = pd.DataFrame({'Type':['Likes','Replies','Retweets'],'Count':[likes,replies,retweets]})
fig_eng_break = px.pie(eng_types, names='Type', values='Count', title='Engagement Breakdown (Likes / Replies / Retweets)')
fig_eng_break = beautify_fig(fig_eng_break, "Engagement Breakdown")
fig_eng_break.write_html(OUT/"engagement_breakdown.html", include_plotlyjs='cdn')

# 9) Impressions vs Engagement scatter (with hover)
# sample if too large
scatter_df = df.dropna(subset=['impressions','engagement_score'])
if scatter_df.shape[0] > 2000:
    scatter_df = scatter_df.sample(2000, random_state=1)
fig_scatter = px.scatter(scatter_df, x='impressions', y='engagement_score', color='creator',
                         hover_data=['tweet_url','week_name','post_date'],
                         labels={'impressions':'Impressions','engagement_score':'Engagement Score'},
                         title='Impressions vs Engagement Score')
fig_scatter = beautify_fig(fig_scatter, "Impressions vs Engagement Score (sampled)")
fig_scatter.write_html(OUT/"impressions_vs_engagement.html", include_plotlyjs='cdn')

# Update top_posts variable to include impressions if not already (for CSV we already do)
if 'impressions' not in top_posts.columns:
    if 'impressions' in df.columns:
        # join impressions into top_posts by tweet_url (best effort)
        if 'tweet_url' in top_posts.columns and 'tweet_url' in df.columns:
            top_posts = top_posts.merge(df[['tweet_url','impressions']], on='tweet_url', how='left')
    else:
        top_posts['impressions'] = pd.NA

# Save updated CSV for top_posts
top_posts.to_csv(OUT/"top_individual_posts.csv", index=False)

# ----------------- Simple combined dashboard HTML (embeds the charts) -----------------
dashboard_parts = [
    "week_num_contents.html",
    "week_total_engagement.html",
    "combined_week.html",
    "creator_weekly_trend.html",
    "top_creators_alltime.html",
    "top_avg_engagement.html",
    "top_posts_by_impressions.html",
    "engagement_breakdown.html",
    "impressions_vs_engagement.html"
]

dashboard_html = """<!doctype html>
<html>
  <head>
    <meta charset="utf-8"/>
    <title>Creators Dashboard</title>
    <style>
      body { font-family: Arial, sans-serif; background:#fff; color:#111; margin: 20px; }
      .frame { width: 100%; height: 520px; border: 1px solid #e8e8e8; margin-bottom: 28px; box-shadow: 0 2px 6px rgba(0,0,0,0.03); }
      h1 { text-align:center; margin-bottom:30px; }
    </style>
  </head>
  <body>
    <h1>Creators Dashboard</h1>
"""
for fname in dashboard_parts:
    path = fname
    dashboard_html += f'<div><iframe class="frame" src="{path}" frameborder="0"></iframe></div>\n'

dashboard_html += "</body></html>"

with open(OUT/"dashboard.html", "w", encoding="utf-8") as f:
    f.write(dashboard_html)

print("Visualization files written to:", OUT)
print("Open output/dashboard.html to view the combined dashboard.")
# -------------------- END VISUALIZATION BLOCK --------------------



