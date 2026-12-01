# Northwind Data Room

This folder holds reference material for the **Northwind Freight Co.** analytics team.

## Contents

- `customers.csv` – customer master extract
- `ops_standup_2026-11-03.txt` – raw standup notes
- `CHANGELOG.md` – changes to this data room

## Conventions

1. Dates are ISO 8601 (`YYYY-MM-DD`).
2. Money is in Indian rupees unless stated.
3. Never commit personal data.

## Quick query

```sql
SELECT region, SUM(revenue) FROM shipments GROUP BY region;
```

| Folder | Owner | Refresh |
|---|---|---|
| finance/ | Kabir | Monthly |
| ops/ | Arjun | Daily |
