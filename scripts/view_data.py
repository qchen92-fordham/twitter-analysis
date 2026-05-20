#!/usr/bin/env python3
"""Quick script to view what's in the database."""

import sqlite3
import json

conn = sqlite3.connect("data/twitter_insights.db")

print("=== CONVERSATIONS (last 10) ===")
rows = conn.execute(
    "SELECT id, text, status FROM conversations ORDER BY ingested_at DESC LIMIT 10"
).fetchall()
if rows:
    for r in rows:
        print(f"  ID: {r[0]}")
        print(f"  Text: {r[1][:80]}")
        print(f"  Status: {r[2]}")
        print()
else:
    print("  (no data yet — submit some tweets first)")

print("=== INSIGHTS (Grok analysis results, last 10) ===")
rows = conn.execute("""
    SELECT c.text, i.sentiment_score, i.clusters, i.confidence, i.reasoning
    FROM insights i
    JOIN conversations c ON c.id = i.conversation_id
    ORDER BY i.analyzed_at DESC
    LIMIT 10
""").fetchall()
if rows:
    for r in rows:
        clusters = json.loads(r[2]) if isinstance(r[2], str) else r[2]
        sentiment = "positive" if r[1] > 0.1 else ("negative" if r[1] < -0.1 else "neutral")
        print(f"  Text: {r[0][:70]}")
        print(f"  Sentiment: {r[1]:+.2f} ({sentiment})")
        print(f"  Clusters: {clusters}")
        print(f"  Confidence: {r[3]:.0%}")
        print(f"  Reasoning: {r[4]}")
        print()
else:
    print("  (no results yet — wait for Grok to process then re-run)")

conn.close()
