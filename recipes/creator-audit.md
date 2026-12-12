# Recipe: Batch Creator Health & Outlier Audit

Use this recipe to screen 3–10 candidate creators (sponsorship vetting, partnership outreach, or niche benchmarking) using deterministic median vs. outlier signals.

## Step 1: Zero-Cost Preflight Quote

```bash
yichen-research quote \
  --action profile \
  --target "youtube:@creator_a" \
  --target "tiktok:@creator_b" \
  --target "x:@creator_c" \
  --limit 20
```

Verify `invalid_items == 0`. Inspect estimates, upper bounds and reservations. Use a paid tier only with explicit consent and a per-run `--max-credits` budget. The examples below use public sources. YouTube comments require an authorized official or paid route.

## Step 2: Fetch Profiles & Recent 20 Posts

```bash
yichen-research --tier free profiles \
  "youtube:@creator_a" \
  "tiktok:@creator_b" \
  "x:@creator_c" \
  --limit 20 > work_creators.json
```

For recurring weekly tracking of the same roster, add `--state-file .research_state.json --stream creator_roster` so subsequent runs skip previously seen records. Check timestamps and content coverage before inferring publishing cadence.

## Step 3: Local Outlier & Median Analysis (0 credits)

```bash
yichen-research aggregate work_creators.json --token-budget 8000 --top-n 20
```

Inspect:
- `median_views` and `median_likes` (far more reliable than arithmetic mean when one viral post skews averages).
- `views_vs_median` per post to spot repeatable formats vs. one-off spikes.
- `approx_metrics` and omitted metrics so approximate display counts (e.g. `"1.2万"` -> `12000*`) or hidden counters (`null`) are never misreported as exact zeros.

## Step 4: Spot-Check Comment Quality on Top Posts

Pick 2–3 highest-engagement posts and pull top 20 popular comments to inspect genuine buyer intent vs. low-signal chatter:

```bash
yichen-research quote --action comments --target "<post_url_1>" --target "<post_url_2>" --limit 20
yichen-research --tier free comments "<post_url_1>" "<post_url_2>" --limit 20 --sort popular --format markdown
```

## Evaluation Checklist

- **Baseline consistency**: Compare median views/likes against follower count.
- **Topic fit**: Check titles/text of the last 20 posts for audience relevance.
- **Audience quality**: Classify top comments into product questions, purchase intent, or generic reactions.
- **Evidence links**: Preserve `canonical_url` for every cited outlier post.
