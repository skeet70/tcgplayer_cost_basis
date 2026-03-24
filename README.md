# TCGplayer Cost Basis Calculator

Calculate cost basis for cards both bought and sold on TCGPlayer by matching sold items to your purchase history using FIFO (First In, First Out) accounting.

WARNING: nothing here is tax advice, and this script was written with AI assistance. Do with it what you will, but it was useful for me and may save others time reverse engineering the APIs involved.
EXTRA WARNING: this works as of March 2026. None of the APIs used here are official or stable, so it may not work in the future, but may serve as a starting point still.

## Features

- Fetches seller order details via TCGplayer API
- Scrapes buyer order history from TCGplayer store
- Matches sold cards to purchases by Card Name + Set
- FIFO matching when multiple purchases exist
- Caches buyer history to avoid re-fetching (only current year refreshed)
- Generates CSV report with cost basis and profit per item

## Requirements

- Python 3.12+
- Dependencies: `requests`, `beautifulsoup4`, `pandas`, `lxml`

### Using Nix (recommended)

```bash
cd tcgplayer_cost_basis
direnv allow  # or: nix develop
```

### Using pip

```bash
pip install requests beautifulsoup4 pandas lxml
```

## Setup

### 1. Export your seller orders CSV

Download your order list from the TCGplayer Seller Portal.

### 2. Get browser cookies

The tool needs your TCGplayer session cookies. After logging in:

**Option A: Copy as cURL (easiest)**
1. Go to `store.tcgplayer.com/myaccount/orderhistory`
2. Open DevTools → Network tab
3. Refresh the page
4. Right-click any request → Copy → Copy as cURL
5. Paste the entire cURL command into `cookie.txt`

**Option B: Export as JSON**
1. Use a browser extension like EditThisCookie or Cookie-Editor
2. Export cookies for tcgplayer.com
3. Save as `cookies.json`

**Option C: Console export**
```javascript
copy(JSON.stringify(
  document.cookie.split(';').map(c => {
    const [name, ...v] = c.trim().split('=');
    return {name, value: v.join('='), domain: 'tcgplayer.com'};
  })
));
```
Paste into `cookies.json`.

## Usage

```bash
python tcg_cost_basis.py seller_orders.csv --cookies cookie.txt
```

### Options

```
positional arguments:
  seller_csv            Path to seller orders CSV file

options:
  -c, --cookies FILE    Path to cookies file (required)
  -o, --output FILE     Output CSV file (default: cost_basis_report.csv)
  --start-year YEAR     Earliest year to fetch buyer orders (default: 2016)
  --test-auth           Test authentication and exit
```

### Examples

```bash
# Basic usage
python tcg_cost_basis.py orders.csv -c cookie.txt

# Custom output file
python tcg_cost_basis.py orders.csv -c cookie.txt -o report_2024.csv

# Only fetch purchases from 2020 onwards
python tcg_cost_basis.py orders.csv -c cookie.txt --start-year 2020

# Test if cookies are working
python tcg_cost_basis.py orders.csv -c cookie.txt --test-auth
```

## Output

The generated CSV includes:
- Order ID, Date, Card Name, Set, Condition
- Quantity Sold, Sale Price, Total Sale
- Cost Basis, Profit
- Match Status (exact_match, partial_match, no_match)
- Matched From (which purchase order was used)

Summary statistics are appended at the bottom of the CSV.

## Caching

Buyer order history is cached to `buyer_orders_cache.json`:
- Past years are cached permanently (marked complete)
- Current year is always re-fetched
- Delete the cache file to force a full refresh

## Matching Logic

Cards are matched by **Card Name + Set Name**:
1. **Exact match**: Same name, set, and condition
2. **Relaxed match**: Same name and set (any condition)
3. **No match**: Card not found in purchase history

FIFO is used when multiple purchases match - oldest purchases are consumed first.

## Limitations

- Only matches purchases made on TCGplayer (not other sources)
- Requires valid session cookies (may expire)
