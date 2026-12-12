# Recipe: Cross-Platform Social Competitor Teardown

Use this recipe to map a competitor's positioning, breakout content hooks, and audience pain points across public social platforms (free-first via `social`).

## Scope & Budget Guardrails

- Active provider: `social` (free-first; escalates to paid batch only when `SOCIALBATCH_API_KEY` is configured)
- Default page size: `--limit 20`
- Inspect the quote and reservations before paid work. Only enable a paid route with approval and a per-run `--max-credits` ceiling. Public examples below may yield limited results. YouTube comments require an authorized official or paid route.

## Step 1: Check Platform Availability (0 credits)

```bash
yichen-research providers
yichen-research status
```

Confirm target platforms are online and none of your required actions appear in `paused_actions`.

## Step 2: Cross-Platform Topic Discovery (Quote -> Search)

Pick 2–3 core platforms where the competitor's buyers are active (for example `youtube`, `tiktok`, `x`, `instagram`, `bilibili`, `douyin`).

```bash
# Quote first (0 credits)
yichen-research quote \
  --action search \
  --target "youtube:<brand or category>" \
  --target "tiktok:<brand or category>" \
  --target "x:<brand or category>" \
  --limit 20

# Execute and save full normalized JSON for local aggregation
yichen-research --tier free search \
  --query "youtube:<brand or category>" \
  --query "tiktok:<brand or category>" \
  --query "x:<brand or category>" \
  --limit 20 > work_search.json

# Compress into an 8,000-token Agent brief with outlier ratios
yichen-research aggregate work_search.json --token-budget 8000 --top-n 15
```

## Step 3: Competitor Profile & Recent Post Cadence (Quote -> Profiles)

```bash
yichen-research quote \
  --action profile \
  --target "x:@<competitor_handle>" \
  --target "youtube:@<competitor_channel>" \
  --limit 20

yichen-research --tier free profiles \
  "x:@<competitor_handle>" \
  "youtube:@<competitor_channel>" \
  --limit 20 > work_profiles.json

yichen-research aggregate work_profiles.json --token-budget 8000 --top-n 15
```

## Step 4: Deep-Dive Breakout Posts + Transcripts (Quote -> Posts)

Select the top 3–5 outlier videos/posts (`views_vs_median >= 2.0`) from Step 3.

```bash
yichen-research quote \
  --action post \
  --target "<top_post_url_1>" \
  --target "<top_post_url_2>" \
  --include-transcript

yichen-research --tier free posts \
  "<top_post_url_1>" \
  "<top_post_url_2>" \
  --include-transcript \
  --format markdown
```

## Step 5: Audience Objections & Feature Requests (Quote -> Comments)

```bash
yichen-research quote \
  --action comments \
  --target "<top_post_url_1>" \
  --target "<top_post_url_2>" \
  --limit 20

yichen-research --tier free comments \
  "<top_post_url_1>" \
  "<top_post_url_2>" \
  --limit 20 \
  --sort popular > work_comments.json

yichen-research aggregate work_comments.json --token-budget 6000 --top-n 20
```

## Synthesis Deliverable

Ask the Agent to output:
1. **Positioning & Hook Matrix**: recurring opening hooks from transcripts of outlier posts (`views_vs_median`).
2. **Channel Distribution**: posting cadence and median engagement per platform (flag omitted counts, excerpt-only results and incomplete history).
3. **Unmet Audience Pain Points**: top recurring questions, pricing objections, and feature gaps clustered from comments, with canonical URLs as evidence.
