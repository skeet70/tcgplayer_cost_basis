#!/usr/bin/env python3
"""
TCGplayer Cost Basis Calculator

Calculates cost basis for TCGplayer sales by:
1. Parsing seller order CSV to get sold items
2. Fetching seller portal order details via API/scraping
3. Fetching buyer order history to get purchase prices
4. Matching sold cards to purchases using Name+Set with FIFO

Authentication:
    Uses browser cookies exported to a JSON file. Log in to TCGplayer
    in your browser, then export cookies using a browser extension.

Usage:
    python tcg_cost_basis.py seller_orders.csv --cookies cookies.json --output report.csv
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from collections import defaultdict
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class SoldItem:
    """Represents an item sold through the seller portal."""
    order_id: str
    order_date: datetime
    card_name: str
    set_name: str
    condition: str
    quantity: int
    sale_price: float  # Price per unit
    total_sale: float  # Total for this line item


@dataclass
class PurchasedItem:
    """Represents an item purchased through buyer account."""
    order_id: str
    order_date: datetime
    card_name: str
    set_name: str
    condition: str
    quantity: int
    price_paid: float  # Price per unit
    remaining_quantity: int = field(default=0)  # For FIFO tracking

    def __post_init__(self):
        if self.remaining_quantity == 0:
            self.remaining_quantity = self.quantity


@dataclass
class CostBasisEntry:
    """Final cost basis calculation for a sold item."""
    order_id: str
    order_date: str
    card_name: str
    set_name: str
    condition: str
    quantity_sold: int
    sale_price: float
    total_sale: float
    cost_basis: float
    profit: float
    match_status: str
    matched_from: str  # Description of where cost basis came from


# =============================================================================
# API Client
# =============================================================================

class TCGPlayerClient:
    """HTTP client for TCGplayer using direct API calls."""

    # Real API endpoints discovered from browser network inspection
    SELLER_ORDER_API = "https://order-management-api.tcgplayer.com/orders"
    BUYER_PORTAL_BASE = "https://www.tcgplayer.com"

    def __init__(self, cookies_file: Optional[str] = None):
        self.session = requests.Session()

        # Set headers to match browser requests
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15',
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'Connection': 'keep-alive',
            'Origin': 'https://sellerportal.tcgplayer.com',
            'Referer': 'https://sellerportal.tcgplayer.com/',
        })

        if cookies_file:
            self.load_cookies(cookies_file)

    def load_cookies(self, cookies_file: str):
        """
        Load cookies from a file.

        Supports formats:
        - Full cURL command (copied from browser DevTools)
        - JSON array: [{"name": "x", "value": "y", "domain": "z"}, ...]
        - JSON object: {"name": "value", ...}
        - Raw cookie string: name1=value1; name2=value2; ...
        """
        print(f"Loading cookies from: {cookies_file}")

        with open(cookies_file, 'r') as f:
            content = f.read().strip()

        # Check if it's a cURL command
        if content.startswith('curl '):
            cookie_string = self._extract_cookie_from_curl(content)
            if cookie_string:
                self._parse_cookie_string(cookie_string)
            else:
                print("Warning: Could not find cookie header in cURL command")
            print(f"Loaded {len(self.session.cookies)} cookies")
            return

        # Try to parse as JSON first
        try:
            cookies_data = json.loads(content)

            if isinstance(cookies_data, list):
                for cookie in cookies_data:
                    if isinstance(cookie, dict):
                        name = cookie.get('name', cookie.get('Name', ''))
                        value = cookie.get('value', cookie.get('Value', ''))
                        domain = cookie.get('domain', cookie.get('Domain', 'tcgplayer.com'))

                        if name and value:
                            if domain.startswith('.'):
                                domain = domain[1:]
                            self.session.cookies.set(name, value, domain=domain)
            elif isinstance(cookies_data, dict):
                for name, value in cookies_data.items():
                    self.session.cookies.set(name, value, domain='tcgplayer.com')

        except json.JSONDecodeError:
            # Treat as raw cookie string: name1=value1; name2=value2; ...
            self._parse_cookie_string(content)

        print(f"Loaded {len(self.session.cookies)} cookies")

    def _extract_cookie_from_curl(self, curl_command: str) -> Optional[str]:
        """Extract the cookie header value from a cURL command."""
        # Look for various cookie formats in cURL:
        # -b 'cookies' or --cookie 'cookies' (cURL's cookie flag)
        # -H 'cookie: ...' or -H "cookie: ..." (header format)
        patterns = [
            r"-b\s+'([^']+)'",                    # -b 'cookies'
            r'-b\s+"([^"]+)"',                    # -b "cookies"
            r"--cookie\s+'([^']+)'",              # --cookie 'cookies'
            r'--cookie\s+"([^"]+)"',              # --cookie "cookies"
            r"-H\s+'[Cc]ookie:\s*([^']+)'",       # -H 'cookie: ...'
            r'-H\s+"[Cc]ookie:\s*([^"]+)"',       # -H "cookie: ..."
            r"--header\s+'[Cc]ookie:\s*([^']+)'", # --header 'cookie: ...'
            r'--header\s+"[Cc]ookie:\s*([^"]+)"', # --header "cookie: ..."
        ]

        for pattern in patterns:
            match = re.search(pattern, curl_command, re.DOTALL)
            if match:
                return match.group(1)

        return None

    def _parse_cookie_string(self, cookie_string: str):
        """Parse a raw cookie string (from browser or curl command)."""
        # Handle if it starts with "Cookie: " (copied from curl)
        if cookie_string.lower().startswith('cookie:'):
            cookie_string = cookie_string[7:].strip()

        # Also handle if wrapped in quotes
        cookie_string = cookie_string.strip("'\"")

        for part in cookie_string.split(';'):
            part = part.strip()
            if '=' in part:
                name, value = part.split('=', 1)
                name = name.strip()
                value = value.strip()
                if name and value:
                    # Set for multiple domains to cover all TCGplayer portals
                    for domain in ['tcgplayer.com', 'www.tcgplayer.com', 'store.tcgplayer.com', 'order-management-api.tcgplayer.com']:
                        self.session.cookies.set(name, value, domain=domain)

    def test_auth(self) -> bool:
        """Test if authentication is working by hitting the seller order API."""
        # Try to access an order endpoint - will fail with 401/403 if not authenticated
        # We use a dummy order ID just to test auth
        resp = self.session.get(
            f"{self.SELLER_ORDER_API}/test?api-version=2.0",
            allow_redirects=False
        )
        # 401/403 = not authenticated, 404 = authenticated but order not found (good!)
        # 200 would mean we somehow found an order
        return resp.status_code in (200, 404)

    def get_seller_order_details(self, order_id: str) -> list[SoldItem]:
        """Fetch details for a specific seller order from the API."""
        url = f"{self.SELLER_ORDER_API}/{order_id}?api-version=2.0"

        try:
            resp = self.session.get(url)
            resp.raise_for_status()
            data = resp.json()
            return self._parse_seller_order_json(order_id, data)
        except requests.exceptions.HTTPError as e:
            print(f"  Error fetching order {order_id}: HTTP {e.response.status_code}")
            return []
        except Exception as e:
            print(f"  Error fetching order {order_id}: {e}")
            return []

    def _parse_seller_order_json(self, order_id: str, data: dict) -> list[SoldItem]:
        """
        Parse seller order from JSON API response.

        Product name format: "Game - Set: Card Name - #Number - Condition"
        Example: "Magic - Modern Masters 2015: Emrakul, the Aeons Torn - #3 - Lightly Played"
        """
        items = []

        # Parse order date
        order_date = datetime.now()
        if 'createdAt' in data:
            try:
                order_date = datetime.fromisoformat(data['createdAt'].replace('Z', '+00:00'))
            except (ValueError, AttributeError):
                pass

        # Parse products
        for product in data.get('products', []):
            try:
                # Parse the combined name field
                full_name = product.get('name', '')
                card_name, set_name, condition = self._parse_product_name(full_name)

                quantity = int(product.get('quantity', 1))
                unit_price = float(product.get('unitPrice', 0))
                extended_price = float(product.get('extendedPrice', unit_price * quantity))

                if card_name:
                    items.append(SoldItem(
                        order_id=order_id,
                        order_date=order_date,
                        card_name=card_name,
                        set_name=set_name,
                        condition=condition,
                        quantity=quantity,
                        sale_price=unit_price,
                        total_sale=extended_price
                    ))
            except Exception as e:
                print(f"  Warning: Could not parse product: {e}")
                continue

        return items

    def _parse_product_name(self, full_name: str) -> tuple[str, str, str]:
        """
        Parse TCGplayer product name format.

        Format: "Game - Set: Card Name (Num) - #Collector/Total - Condition [Variant]"
        Examples:
          "Pokemon - Jungle: Jolteon (20) - #20/64 - Moderately Played Unlimited"
          "Magic - Modern Masters 2015: Emrakul, the Aeons Torn - #3 - Lightly Played"
          "Magic - Ravnica: City of Guilds: Cloudstone Curio"

        Returns: (card_name, set_name, condition)
        """
        condition = "Near Mint"  # Default
        set_name = ""
        card_name = full_name

        # Extract condition - it appears BEFORE variant terms like Unlimited/Holofoil
        # Pattern: " - Condition [Variant...]" where Variant is optional
        condition_patterns = [
            'Near Mint', 'Lightly Played', 'Moderately Played',
            'Heavily Played', 'Damaged', 'Unopened'
        ]
        for cond in condition_patterns:
            # Look for condition anywhere after " - " (not just at end)
            cond_match = re.search(rf' - ({re.escape(cond)})\b', full_name)
            if cond_match:
                condition = cond
                # Remove everything from " - Condition" onwards
                full_name = full_name[:cond_match.start()]
                break

        # Remove collector number if present (e.g., " - #20/64" or " - #3")
        number_match = re.search(r' - #[\d/]+[a-zA-Z]?$', full_name)
        if number_match:
            full_name = full_name[:number_match.start()]

        # Split "Game - Set: Card Name"
        # First split by " - " to get game and the rest
        parts = full_name.split(' - ', 1)
        if len(parts) == 2:
            game = parts[0]  # e.g., "Pokemon" or "Magic"
            rest = parts[1]  # e.g., "Jungle: Jolteon (20)"

            # Split by ": " to separate set from card name
            # Handle cases like "Ravnica: City of Guilds: Cloudstone Curio"
            if ': ' in rest:
                # Find the LAST colon to split set from card name
                # But for Pokemon, format is "Set: CardName (Num)"
                colon_idx = rest.find(': ')
                set_name = rest[:colon_idx]
                card_name = rest[colon_idx + 2:]

                # Remove parenthetical collector numbers from card name: "Jolteon (20)" -> "Jolteon"
                card_name = re.sub(r'\s*\(\d+\)\s*$', '', card_name)
            else:
                # No colon, treat the whole thing as card name
                set_name = ""
                card_name = rest
        else:
            # Couldn't parse, use the whole thing as card name
            set_name = ""
            card_name = full_name

        return card_name.strip(), set_name.strip(), condition

    def get_buyer_order_history(self, start_year: int = 2016, cache_file: str = "buyer_orders_cache.json") -> list[PurchasedItem]:
        """
        Fetch buyer order history from the TCGplayer store API.

        Uses a cache file to avoid re-fetching historical years that won't change.
        Only the current year is always re-fetched.

        Args:
            start_year: Earliest year to fetch orders from (default: 2016)
            cache_file: Path to cache file for buyer orders

        Returns:
            List of PurchasedItem objects sorted by date (oldest first for FIFO)
        """
        all_items = []
        current_year = datetime.now().year

        # Load existing cache
        cache = self._load_buyer_cache(cache_file)

        # Determine which years need fetching
        years_to_fetch = []
        for year in range(start_year, current_year + 1):
            if year == current_year:
                # Always re-fetch current year
                years_to_fetch.append(year)
            elif str(year) not in cache or not cache[str(year)].get('complete', False):
                # Fetch if not cached or incomplete
                years_to_fetch.append(year)
            else:
                # Use cached data
                cached_items = self._items_from_cache(cache[str(year)]['items'])
                all_items.extend(cached_items)
                print(f"  {year}: loaded {len(cached_items)} items from cache")

        if years_to_fetch:
            # Get CSRF token for fetching
            csrf_token = self._get_buyer_csrf_token()
            if not csrf_token:
                print("Warning: Could not get CSRF token for buyer history")
                if not all_items:
                    return []
            else:
                # Fetch needed years
                for year in years_to_fetch:
                    print(f"  Fetching orders from {year}...")
                    items = self._fetch_buyer_orders_for_year(year, csrf_token)
                    all_items.extend(items)

                    # Cache the results (mark complete if not current year)
                    cache[str(year)] = {
                        'items': self._items_to_cache(items),
                        'complete': year != current_year,
                        'fetched_at': datetime.now().isoformat()
                    }
                    time.sleep(0.3)  # Rate limiting

                # Save updated cache
                self._save_buyer_cache(cache_file, cache)

        # Sort by date (oldest first for FIFO)
        all_items.sort(key=lambda x: x.order_date)
        print(f"Found {len(all_items)} purchased items total")
        return all_items

    def _load_buyer_cache(self, cache_file: str) -> dict:
        """Load buyer orders cache from file."""
        if os.path.exists(cache_file):
            try:
                with open(cache_file, 'r') as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                pass
        return {}

    def _save_buyer_cache(self, cache_file: str, cache: dict):
        """Save buyer orders cache to file."""
        with open(cache_file, 'w') as f:
            json.dump(cache, f, indent=2)
        print(f"  Cache saved to {cache_file}")

    def _items_to_cache(self, items: list[PurchasedItem]) -> list[dict]:
        """Convert PurchasedItem list to cacheable dict format."""
        return [
            {
                'order_id': item.order_id,
                'order_date': item.order_date.isoformat(),
                'card_name': item.card_name,
                'set_name': item.set_name,
                'condition': item.condition,
                'quantity': item.quantity,
                'price_paid': item.price_paid,
            }
            for item in items
        ]

    def _items_from_cache(self, cached: list[dict]) -> list[PurchasedItem]:
        """Convert cached dict format back to PurchasedItem list."""
        items = []
        for c in cached:
            items.append(PurchasedItem(
                order_id=c['order_id'],
                order_date=datetime.fromisoformat(c['order_date']),
                card_name=c['card_name'],
                set_name=c['set_name'],
                condition=c['condition'],
                quantity=c['quantity'],
                price_paid=c['price_paid'],
            ))
        return items

    def _get_buyer_csrf_token(self) -> Optional[str]:
        """Get the CSRF token from the order history page."""

        # Step 1: Call the revalidate endpoint first (required by TCGplayer)
        revalidate_url = "https://www.tcgplayer.com/login/revalidate?returnUrl=/MyAccount/OrderHistory"
        try:
            revalidate_resp = self.session.get(revalidate_url, headers={
                'X-Requested-With': 'XMLHttpRequest',
                'Origin': 'https://store.tcgplayer.com',
                'Referer': 'https://store.tcgplayer.com/',
            }, allow_redirects=True)
            print(f"  Revalidation status: {revalidate_resp.status_code}")
        except Exception as e:
            print(f"  Revalidation failed: {e}")

        # Step 2: Now fetch the order history page
        url = "https://store.tcgplayer.com/myaccount/orderhistory"

        try:
            resp = self.session.get(url, allow_redirects=True)
            resp.raise_for_status()
        except Exception as e:
            print(f"  Error fetching order history page: {e}")
            return None

        # Check if we got redirected to login
        if 'login' in resp.url.lower():
            print(f"  Redirected to login page - cookies may not be valid for store.tcgplayer.com")
            return None

        soup = BeautifulSoup(resp.text, 'lxml')

        # Look for the CSRF token in various places
        # 1. Hidden input field
        token_input = soup.find('input', {'name': '__RequestVerificationToken'})
        if token_input:
            return token_input.get('value', '')

        # 2. Meta tag
        token_meta = soup.find('meta', {'name': '__RequestVerificationToken'})
        if token_meta:
            return token_meta.get('content', '')

        # 3. Search in all hidden inputs
        for hidden in soup.find_all('input', {'type': 'hidden'}):
            name = hidden.get('name', '')
            if 'token' in name.lower() or 'verification' in name.lower():
                print(f"  Found potential token field: {name}")
                return hidden.get('value', '')

        # Debug: save page for inspection
        print(f"  Could not find CSRF token. Page title: {soup.title.string if soup.title else 'No title'}")
        print(f"  Final URL: {resp.url}")

        return None

    def _fetch_buyer_orders_for_year(self, year: int, csrf_token: str) -> list[PurchasedItem]:
        """Fetch buyer orders for a specific year (with pagination)."""
        post_url = "https://store.tcgplayer.com/MyAccount/OrderHistory"
        get_url = "https://store.tcgplayer.com/myaccount/orderhistory"

        headers = {
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': 'https://store.tcgplayer.com',
            'Referer': 'https://store.tcgplayer.com/myaccount/orderhistory',
            '__RequestVerificationToken': csrf_token,
        }

        data = {
            '__RequestVerificationToken': csrf_token,
            'ClearSessionFilters': 'true',
            'SearchString': '',
            'DateRange': str(year),
        }

        all_items = []

        try:
            # Step 1: POST to set the year filter
            resp = self.session.post(post_url, headers=headers, data=data)
            resp.raise_for_status()

            # Step 2: GET pages until no more orders
            page = 1
            while True:
                page_url = get_url if page == 1 else f"{get_url}?PageNumber={page}"
                get_resp = self.session.get(page_url)
                get_resp.raise_for_status()

                items = self._parse_buyer_history_html(get_resp.text, year)
                if not items:
                    break  # No more orders on this page

                all_items.extend(items)
                print(f"    Page {page}: {len(items)} items")

                # Check if there are more pages
                if f'PageNumber={page + 1}' not in get_resp.text:
                    break

                page += 1
                time.sleep(0.2)  # Rate limiting between pages

        except Exception as e:
            print(f"  Error fetching orders for {year}: {e}")

        return all_items

    def _parse_buyer_history_html(self, html: str, year: int) -> list[PurchasedItem]:
        """
        Parse buyer order history from HTML response.

        TCGplayer HTML structure:
        <div class="orderWrap">
            <div class="orderHeader">Order # 00073-FD999A-7244C | Order Date: 3/23/2016 | ...</div>
            <div class="orderContent">
                <table class="orderTable">
                    <tr>
                        <td class="orderHistoryItems"><a href="/magic/set/card">Card Name</a><br />Set Name</td>
                        <td class="orderHistoryDetail">Rarity: U<br />Condition: Moderately Played</td>
                        <td class="orderHistoryPrice">$6.60</td>
                        <td class="orderHistoryQuantity">1</td>
                    </tr>
                </table>
            </div>
        </div>
        """
        soup = BeautifulSoup(html, 'lxml')
        items = []

        # Find order containers using TCGplayer's actual class
        order_containers = soup.select('div.orderWrap')

        if not order_containers:
            # Fallback: try finding by order ID pattern
            order_containers = soup.find_all('div', class_=lambda c: c and 'order' in c.lower() if c else False)

        for order_elem in order_containers:
            order_items = self._parse_buyer_order_element(order_elem, year)
            items.extend(order_items)

        return items

    def _parse_buyer_order_element(self, order_elem, year: int) -> list[PurchasedItem]:
        """
        Parse a single buyer order from HTML element.

        Extracts order ID, date, and all line items from the order container.
        """
        items = []

        # Extract order ID from orderHeader
        order_header = order_elem.select_one('.orderHeader')
        header_text = order_header.get_text(' ', strip=True) if order_header else order_elem.get_text(' ', strip=True)

        order_id = ""
        # Pattern: "Order Number 00073-FD999A-7244C" (number on same line after label)
        order_id_match = re.search(r'Order\s*Number\s*([A-Z0-9-]+)', header_text, re.IGNORECASE)
        if order_id_match:
            order_id = order_id_match.group(1)

        # Extract order date
        order_date = datetime(year, 1, 1)  # Default to start of year
        # Try multiple date formats
        date_patterns = [
            # "September 08, 2016" or "March 23, 2016"
            (r'((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4})', '%B %d, %Y'),
            (r'((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4})', '%B %d %Y'),
            # "3/23/2016"
            (r'(\d{1,2}/\d{1,2}/\d{4})', '%m/%d/%Y'),
        ]
        for pattern, fmt in date_patterns:
            date_match = re.search(pattern, header_text)
            if date_match:
                try:
                    date_str = date_match.group(1).replace(',', '')
                    order_date = datetime.strptime(date_str, fmt.replace(',', ''))
                    break
                except ValueError:
                    continue

        # Find all item rows in the orderTable
        item_rows = order_elem.select('table.orderTable tr, .orderTable tr')

        for row in item_rows:
            # Get the cells
            items_cell = row.select_one('td.orderHistoryItems, .orderHistoryItems')
            detail_cell = row.select_one('td.orderHistoryDetail, .orderHistoryDetail')
            price_cell = row.select_one('td.orderHistoryPrice, .orderHistoryPrice')
            qty_cell = row.select_one('td.orderHistoryQuantity, .orderHistoryQuantity')

            if not items_cell:
                continue

            # Extract card name from link
            name_link = items_cell.select_one('a')
            if not name_link:
                continue

            card_name = name_link.get_text(strip=True)
            if not card_name:
                continue

            # Extract set name - it's the text after the <br /> in orderHistoryItems
            # Get full cell text and extract set name (appears after card name)
            cell_text = items_cell.get_text(' ', strip=True)
            set_name = ""
            if card_name in cell_text:
                # Set name follows the card name
                remainder = cell_text.split(card_name, 1)[-1].strip()
                if remainder:
                    # Remove "Sold by SellerName" suffix
                    sold_by_match = re.search(r'\s*Sold by\s+.*$', remainder, re.IGNORECASE)
                    if sold_by_match:
                        remainder = remainder[:sold_by_match.start()].strip()
                    set_name = remainder

            # Extract condition from detail cell
            condition = "Near Mint"  # Default
            if detail_cell:
                detail_text = detail_cell.get_text(' ', strip=True)
                cond_match = re.search(r'Condition:\s*([^|<\n]+)', detail_text)
                if cond_match:
                    condition = cond_match.group(1).strip()

            # Extract price
            price_paid = 0.0
            if price_cell:
                price_text = price_cell.get_text(strip=True)
                price_match = re.search(r'\$\s*([\d,]+\.?\d*)', price_text)
                if price_match:
                    price_paid = float(price_match.group(1).replace(',', ''))

            # Extract quantity
            quantity = 1
            if qty_cell:
                qty_text = qty_cell.get_text(strip=True)
                try:
                    quantity = int(qty_text)
                except ValueError:
                    pass

            items.append(PurchasedItem(
                order_id=order_id,
                order_date=order_date,
                card_name=card_name,
                set_name=set_name,
                condition=condition,
                quantity=quantity,
                price_paid=price_paid
            ))

        return items


# =============================================================================
# Matching Engine
# =============================================================================

class CardMatcher:
    """
    Matches sold cards to purchases using Name+Set with FIFO.

    Matching priority:
    1. Exact match: Name + Set + Condition
    2. Relaxed match: Name + Set (any condition)
    3. Mark as "no match found" for manual review
    """

    def __init__(self, purchases: list[PurchasedItem]):
        self.inventory: dict[str, list[PurchasedItem]] = defaultdict(list)

        for purchase in purchases:
            exact_key = self._make_key(purchase.card_name, purchase.set_name, purchase.condition)
            relaxed_key = self._make_key(purchase.card_name, purchase.set_name)

            self.inventory[exact_key].append(purchase)
            if exact_key != relaxed_key:
                self.inventory[relaxed_key].append(purchase)

    @staticmethod
    def _normalize(text: str) -> str:
        return text.lower().strip()

    def _make_key(self, card_name: str, set_name: str, condition: str = None) -> str:
        parts = [self._normalize(card_name), self._normalize(set_name)]
        if condition:
            parts.append(self._normalize(condition))
        return "|".join(parts)

    def match(self, sold_item: SoldItem) -> tuple[float, str, str]:
        quantity_needed = sold_item.quantity
        total_cost = 0.0
        matches_used = []

        # Try exact match first
        exact_key = self._make_key(sold_item.card_name, sold_item.set_name, sold_item.condition)
        matched_qty, cost, descriptions = self._consume_from_inventory(exact_key, quantity_needed)

        if matched_qty > 0:
            total_cost += cost
            quantity_needed -= matched_qty
            matches_used.extend(descriptions)

        # Try relaxed match
        if quantity_needed > 0:
            relaxed_key = self._make_key(sold_item.card_name, sold_item.set_name)
            matched_qty, cost, descriptions = self._consume_from_inventory(relaxed_key, quantity_needed)

            if matched_qty > 0:
                total_cost += cost
                quantity_needed -= matched_qty
                matches_used.extend(descriptions)

        original_qty = sold_item.quantity
        if quantity_needed == 0:
            match_status = "exact_match"
        elif quantity_needed < original_qty:
            match_status = "partial_match"
        else:
            match_status = "no_match"

        matched_from = "; ".join(matches_used) if matches_used else "No matching purchase found"
        return total_cost, match_status, matched_from

    def _consume_from_inventory(self, key: str, quantity_needed: int) -> tuple[int, float, list[str]]:
        if key not in self.inventory:
            return 0, 0.0, []

        matched_qty = 0
        total_cost = 0.0
        descriptions = []

        for purchase in self.inventory[key]:
            if quantity_needed <= 0:
                break
            if purchase.remaining_quantity <= 0:
                continue

            take_qty = min(quantity_needed, purchase.remaining_quantity)
            cost = take_qty * purchase.price_paid
            total_cost += cost

            purchase.remaining_quantity -= take_qty
            matched_qty += take_qty
            quantity_needed -= take_qty

            descriptions.append(
                f"Order {purchase.order_id} ({purchase.order_date.strftime('%Y-%m-%d')}): "
                f"{take_qty}x @ ${purchase.price_paid:.2f}"
            )

        return matched_qty, total_cost, descriptions


# =============================================================================
# Parser
# =============================================================================

def parse_seller_orders_csv(csv_path: str) -> list[str]:
    """Parse seller orders CSV to extract order IDs."""
    order_ids = []

    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        order_id_columns = ['Order #', 'Order ID', 'OrderID', 'order_id', 'Order Number', 'OrderNumber']

        for row in reader:
            for col in order_id_columns:
                if col in row and row[col]:
                    order_id = row[col].strip().strip('"')
                    if order_id and order_id not in order_ids:
                        order_ids.append(order_id)
                    break

    return order_ids


# =============================================================================
# Reporter
# =============================================================================

def generate_cost_basis_report(entries: list[CostBasisEntry], output_path: str):
    """Generate CSV report of cost basis calculations with summary."""

    # Calculate summary stats
    total_sales = sum(e.total_sale for e in entries)
    total_cost = sum(e.cost_basis for e in entries)
    total_profit = sum(e.profit for e in entries)
    exact_matches = sum(1 for e in entries if e.match_status == "exact_match")
    partial_matches = sum(1 for e in entries if e.match_status == "partial_match")
    no_matches = sum(1 for e in entries if e.match_status == "no_match")

    # Build data rows
    rows = [
        {
            'Order ID': e.order_id,
            'Order Date': e.order_date,
            'Card Name': e.card_name,
            'Set': e.set_name,
            'Condition': e.condition,
            'Qty Sold': e.quantity_sold,
            'Sale Price (each)': f"${e.sale_price:.2f}",
            'Total Sale': f"${e.total_sale:.2f}",
            'Cost Basis': f"${e.cost_basis:.2f}",
            'Profit': f"${e.profit:.2f}",
            'Match Status': e.match_status,
            'Matched From': e.matched_from
        }
        for e in entries
    ]

    # Add empty row and summary section
    rows.append({col: '' for col in rows[0].keys()})  # Empty row
    rows.append({'Order ID': 'SUMMARY', 'Order Date': '', 'Card Name': '', 'Set': '',
                 'Condition': '', 'Qty Sold': '', 'Sale Price (each)': '',
                 'Total Sale': '', 'Cost Basis': '', 'Profit': '',
                 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Total Items Sold', 'Order Date': len(entries),
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Total Sales', 'Order Date': f"${total_sales:.2f}",
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Total Cost Basis', 'Order Date': f"${total_cost:.2f}",
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Total Profit', 'Order Date': f"${total_profit:.2f}",
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Exact Matches', 'Order Date': exact_matches,
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'Partial Matches', 'Order Date': partial_matches,
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})
    rows.append({'Order ID': 'No Matches', 'Order Date': no_matches,
                 'Card Name': '', 'Set': '', 'Condition': '', 'Qty Sold': '',
                 'Sale Price (each)': '', 'Total Sale': '', 'Cost Basis': '',
                 'Profit': '', 'Match Status': '', 'Matched From': ''})

    df = pd.DataFrame(rows)
    df.to_csv(output_path, index=False)
    print(f"\nReport saved to: {output_path}")

    # Also print to console
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"Total Items Sold: {len(entries)}")
    print(f"Total Sales: ${total_sales:.2f}")
    print(f"Total Cost Basis: ${total_cost:.2f}")
    print(f"Total Profit: ${total_profit:.2f}")
    print(f"\nMatch Status:")
    print(f"  Exact Matches: {exact_matches}")
    print(f"  Partial Matches: {partial_matches}")
    print(f"  No Matches: {no_matches}")
    print("=" * 60)


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Calculate cost basis for TCGplayer sales",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Authentication:
  Export cookies from your browser after logging into TCGplayer.

  Easiest method (cURL copy):
  1. Log into TCGplayer and go to store.tcgplayer.com/myaccount/orderhistory
  2. Open DevTools (Cmd+Option+I / Ctrl+Shift+I) -> Network tab
  3. Refresh the page
  4. Right-click any request to store.tcgplayer.com -> Copy -> Copy as cURL
  5. Paste the entire cURL command into cookie.txt

  Alternative (Console method):
  1. Go to store.tcgplayer.com in DevTools Console tab
  2. Paste and run:
     copy(JSON.stringify(
       document.cookie.split(';').map(c => {
         const [name, ...v] = c.trim().split('=');
         return {name, value: v.join('='), domain: 'tcgplayer.com'};
       })
     ));
  3. Paste into cookies.json

Example:
  python tcg_cost_basis.py seller_orders.csv --cookies cookie.txt
  python tcg_cost_basis.py seller_orders.csv --cookies cookie.txt --start-year 2020
        """
    )

    parser.add_argument('seller_csv', help='Path to seller orders CSV file')
    parser.add_argument('-c', '--cookies', required=True, help='Path to cookies JSON file')
    parser.add_argument('-o', '--output', default='cost_basis_report.csv', help='Output CSV file path')
    parser.add_argument('--start-year', type=int, default=2016, help='Earliest year to fetch buyer orders from (default: 2016)')
    parser.add_argument('--test-auth', action='store_true', help='Test authentication and exit')

    args = parser.parse_args()

    # Verify files exist
    if not os.path.exists(args.seller_csv):
        print(f"ERROR: Seller orders CSV not found: {args.seller_csv}")
        sys.exit(1)

    if not os.path.exists(args.cookies):
        print(f"ERROR: Cookies file not found: {args.cookies}")
        print("\nTo export cookies:")
        print("1. Log into TCGplayer in your browser")
        print("2. Go to store.tcgplayer.com")
        print("3. Open DevTools (Cmd+Option+I / Ctrl+Shift+I)")
        print("4. In Console, paste:")
        print()
        print("   copy(JSON.stringify(")
        print("     document.cookie.split(';').map(c => {")
        print("       const [name, ...v] = c.trim().split('=');")
        print("       return {name, value: v.join('='), domain: 'tcgplayer.com'};")
        print("     })")
        print("   ));")
        print()
        print("5. Paste into cookies.json")
        sys.exit(1)

    # Initialize client
    client = TCGPlayerClient(cookies_file=args.cookies)

    # Test auth if requested
    if args.test_auth:
        print("Testing authentication...")
        if client.test_auth():
            print("Authentication successful!")
        else:
            print("Authentication failed. Please re-export cookies after logging in.")
        sys.exit(0)

    # Parse seller orders CSV
    print(f"Parsing seller orders from: {args.seller_csv}")
    order_ids = parse_seller_orders_csv(args.seller_csv)
    print(f"Found {len(order_ids)} orders to process")

    if not order_ids:
        print("ERROR: No order IDs found in CSV")
        sys.exit(1)

    # Fetch buyer order history first (for FIFO)
    print("\n--- Fetching Buyer Order History ---")
    purchases = client.get_buyer_order_history(start_year=args.start_year)

    # Initialize matcher
    matcher = CardMatcher(purchases)

    # Process seller orders
    print("\n--- Processing Seller Orders ---")
    cost_basis_entries = []

    for i, order_id in enumerate(order_ids, 1):
        print(f"[{i}/{len(order_ids)}] Processing order {order_id}")
        sold_items = client.get_seller_order_details(order_id)

        for item in sold_items:
            cost_basis, match_status, matched_from = matcher.match(item)
            profit = item.total_sale - cost_basis

            entry = CostBasisEntry(
                order_id=item.order_id,
                order_date=item.order_date.strftime('%Y-%m-%d'),
                card_name=item.card_name,
                set_name=item.set_name,
                condition=item.condition,
                quantity_sold=item.quantity,
                sale_price=item.sale_price,
                total_sale=item.total_sale,
                cost_basis=cost_basis,
                profit=profit,
                match_status=match_status,
                matched_from=matched_from
            )
            cost_basis_entries.append(entry)

        time.sleep(0.3)  # Rate limiting

    # Generate report
    print("\n--- Generating Report ---")
    generate_cost_basis_report(cost_basis_entries, args.output)


if __name__ == '__main__':
    main()
