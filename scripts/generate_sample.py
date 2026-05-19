#!/usr/bin/env python3
"""
Generate a synthetic sample dataset (data/sample_tweets.csv) that mirrors
the Kaggle Customer Support on Twitter format so the platform can be demoed
without downloading the full 400 MB dataset.

Usage:  python scripts/generate_sample.py --count 500
"""

from __future__ import annotations

import argparse
import csv
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

INBOUND_TEMPLATES = [
    # Delivery
    "@{company} my order #{order} still hasn't arrived. It's been 2 weeks!",
    "@{company} where is my package? Tracking shows nothing since Monday",
    "@{company} my shipment is stuck in transit, can you help? Order #{order}",
    "@{company} the delivery estimate passed 3 days ago and still nothing",
    # Billing
    "@{company} I was charged twice for my subscription this month. Please refund!",
    "@{company} there's an unauthorized charge of ${amount} on my account",
    "@{company} your billing page shows an error when I try to update my card",
    "@{company} I cancelled but you still charged me, fix this immediately",
    # Technical
    "@{company} your app keeps crashing on iOS 17. Totally unusable",
    "@{company} I can't log in to my account, getting 'invalid credentials' even after reset",
    "@{company} the website is down for me, is there an outage?",
    "@{company} dark mode is broken after the latest update",
    # Product
    "@{company} the {product} I received is defective, screen has dead pixels",
    "@{company} wrong item delivered — I ordered {product} not this",
    "@{company} product quality is terrible compared to what was advertised",
    # Praise
    "@{company} just wanted to say your support team is amazing! Fixed my issue in minutes",
    "@{company} love the new update! The {feature} feature is exactly what I needed",
    "@{company} best customer experience I've had in years. Thank you!",
    "@{company} {product} arrived early and it's perfect. 5 stars!",
    # General inquiries
    "@{company} do you ship to Canada? Can't see it as an option at checkout",
    "@{company} what's your return policy for items bought on sale?",
    "@{company} is the {product} compatible with {other}?",
    "@{company} how long does standard shipping usually take?",
    # Urgent complaints
    "@{company} this is UNACCEPTABLE. Third time my order has been lost!",
    "@{company} I've called 5 times with no resolution. Escalating to consumer affairs",
    "@{company} your service is the worst I've ever experienced. Absolute disaster",
    # Feature requests
    "@{company} please add dark mode to your app, it's 2024!",
    "@{company} would love to see bulk export in your dashboard",
    "@{company} any plans to add Apple Pay support?",
]

COMPANIES = ["AmazonHelp", "AppleSupport", "Uber_Support", "SpotifyCares", "Delta", "United"]
PRODUCTS = ["headphones", "smartwatch", "laptop", "phone case", "charger", "keyboard"]
FEATURES = ["offline mode", "batch upload", "smart search", "dark mode", "widgets"]
OTHERS = ["Android", "Windows", "M1 Mac", "iPad", "Alexa"]


def make_tweet() -> dict:
    company = random.choice(COMPANIES)
    template = random.choice(INBOUND_TEMPLATES)
    text = template.format(
        company=company,
        order=random.randint(100000, 999999),
        amount=random.choice([9.99, 19.99, 29.99, 49.99]),
        product=random.choice(PRODUCTS),
        feature=random.choice(FEATURES),
        other=random.choice(OTHERS),
    )
    created_at = datetime.now(timezone.utc) - timedelta(
        days=random.randint(0, 30),
        hours=random.randint(0, 23),
        minutes=random.randint(0, 59),
    )
    return {
        "tweet_id": str(random.randint(10**17, 10**18 - 1)),
        "author_id": f"user_{uuid.uuid4().hex[:8]}",
        "inbound": "True",
        "created_at": created_at.strftime("%a %b %d %H:%M:%S +0000 %Y"),
        "text": text,
        "response_tweet_id": "",
        "in_response_to_tweet_id": "",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--out", type=Path, default=Path("data/sample_tweets.csv"))
    args = parser.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["tweet_id", "author_id", "inbound", "created_at", "text",
                  "response_tweet_id", "in_response_to_tweet_id"]

    with args.out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for _ in range(args.count):
            writer.writerow(make_tweet())

    print(f"Generated {args.count} sample tweets → {args.out}")


if __name__ == "__main__":
    main()
