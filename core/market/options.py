"""The options view: a small, shared, read-only look at one ticker's options.

Phase 1 of docs/specs/OPTIONS_VIEW.md.

- One GET only: Alpaca's options snapshots endpoint on the market data host,
  with the free indicative feed. Alpaca says that feed adjusts quotes and delays
  trades, so every line and record says "indicative, delayed".
- The two nearest expiries at least a day out; at each, the at-the-money call
  and put plus the next strike out on each side. At most ``MAX_CONTRACTS``.
- Each contract keeps its own quote time. The record keeps the fetch time,
  the feed, the source and the data account's label, never a key.
- At most one fetch per ``REFRESH_SECONDS``, only during market hours, shared
  and cached; a failure waits for its next window. Nothing is invented.
- Every contract an agent holds is quoted too, by its symbol, whatever its strike
  (docs/specs/PAPER_TRADING.md, phase 2), so a close always has a price to use. They sit
  under their own ``held`` key, apart from the near-money ``contracts`` that calls,
  the options line and the evidence read.
"""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

SNAPSHOTS_URL = "https://data.alpaca.markets/v1beta1/options/snapshots/{symbol}"
HELD_URL = "https://data.alpaca.markets/v1beta1/options/snapshots"  # By contract symbol.
HELD_BATCH = 100  # Alpaca takes at most 100 symbols per request.
FEED = "indicative"
REFRESH_SECONDS = 30 * 60
TIMEOUT_SECONDS = 10
MAX_CONTRACTS = 10
STRIKE_BAND = Decimal("0.02")      # Strikes within 2% of the price.
EXPIRY_DAYS = 14                    # Look this far ahead for the two nearest expiries.
STALE_QUOTE_SECONDS = 30 * 60
EASTERN = ZoneInfo("America/New_York")
_OCC = re.compile(r"([A-Z]{1,6})(\d{6})([CP])(\d{8})")
_PAPER_KEY = re.compile(r"PK[A-Z0-9]{8,40}")
_SYMBOL = re.compile(r"[A-Z]{1,5}")


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _time(value):
    """ISO time with any number of fractional digits (Alpaca sends nanoseconds)."""
    if not isinstance(value, str):
        return None
    text = value.replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def market_open(moment):
    """Regular US equity-options hours, weekdays 9:30 to 16:00 Eastern (holidays not modelled)."""
    local = moment.astimezone(EASTERN)
    return local.weekday() < 5 and time(9, 30) <= local.time() < time(16, 0)


def _contract(occ, row):
    matched = _OCC.fullmatch(occ)
    if not matched or not isinstance(row, dict):
        return None
    _, yymmdd, kind, strike = matched.groups()
    try:
        expiry = date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:]))
    except ValueError:
        return None
    quote = row.get("latestQuote") if isinstance(row.get("latestQuote"), dict) else {}
    bid, ask = _number(quote.get("bp")), _number(quote.get("ap"))
    if bid is None or ask is None or bid < 0 or ask <= 0 or ask < bid:
        return None
    item = {"symbol": occ, "type": "call" if kind == "C" else "put",
            "strike": float(Decimal(strike) / 1000), "expiration": expiry.isoformat(),
            "bid": float(bid), "ask": float(ask)}
    quoted = _time(quote.get("t"))
    if quoted is not None:
        item["quote_time"] = quoted.astimezone(timezone.utc).isoformat()
    iv = _number(row.get("impliedVolatility"))
    if iv is not None and iv > 0:
        item["iv"] = float(iv.quantize(Decimal("0.0001")))
    greeks = row.get("greeks") if isinstance(row.get("greeks"), dict) else {}
    delta = _number(greeks.get("delta"))
    if delta is not None:
        item["delta"] = float(delta.quantize(Decimal("0.0001")))
    return item


def _pick(contracts, price):
    """Two nearest expiries; at each the ATM pair and the next strike out each side."""
    by_expiry = {}
    for item in contracts:
        by_expiry.setdefault(item["expiration"], []).append(item)
    chosen = []
    for expiry in sorted(by_expiry)[:2]:
        rows = by_expiry[expiry]
        calls = {r["strike"]: r for r in rows if r["type"] == "call"}
        puts = {r["strike"]: r for r in rows if r["type"] == "put"}
        paired = sorted(set(calls) & set(puts))
        if not paired:
            continue
        atm = min(paired, key=lambda strike: (abs(Decimal(str(strike)) - price), strike))
        chosen += [calls[atm], puts[atm]]
        above = [s for s in sorted(calls) if s > atm]
        below = [s for s in sorted(puts) if s < atm]
        if above:
            chosen.append(calls[above[0]])
        if below:
            chosen.append(puts[below[-1]])
    return chosen[:MAX_CONTRACTS]


def fetch(symbol, price, key_id, secret, account, *, http_get, now, underlying_as_of=None):
    """One snapshots GET for ``symbol`` around ``price``. Never raises for data trouble."""
    stamp = now().astimezone(timezone.utc)
    base = {"checked_at": stamp.isoformat(), "symbol": symbol, "feed": FEED, "source": "alpaca-options",
            "account": account}
    if price is None or price <= 0:
        return {**base, "status": "unavailable", "reason": f"no current price for {symbol}"}
    if not (isinstance(key_id, str) and _PAPER_KEY.fullmatch(key_id) and isinstance(secret, str) and secret):
        return {**base, "status": "unavailable", "reason": "no Alpaca paper key is saved for the data account"}
    today = stamp.astimezone(EASTERN).date()
    params = {"feed": FEED, "limit": 1000,
              "expiration_date_gte": (today + timedelta(days=1)).isoformat(),
              "expiration_date_lte": (today + timedelta(days=EXPIRY_DAYS)).isoformat(),
              "strike_price_gte": str((price * (1 - STRIKE_BAND)).quantize(Decimal("0.01"))),
              "strike_price_lte": str((price * (1 + STRIKE_BAND)).quantize(Decimal("0.01")))}
    try:
        response = http_get(SNAPSHOTS_URL.format(symbol=symbol), params=params,
                             headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret},
                             timeout=TIMEOUT_SECONDS, allow_redirects=False)
    except Exception as error:
        return {**base, "status": "unavailable", "reason": f"could not reach options data ({type(error).__name__})"}
    if getattr(response, "status_code", None) != 200:
        return {**base, "status": "unavailable", "reason": f"options data answered {getattr(response, 'status_code', None)}"}
    try:
        data = response.json()
    except Exception:
        data = None
    rows = data.get("snapshots") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {**base, "status": "unavailable", "reason": "options data sent nothing usable"}
    contracts = [c for c in (_contract(occ, row) for occ, row in rows.items()) if c is not None]
    chosen = _pick(contracts, price)
    if not chosen:
        return {**base, "status": "unavailable", "reason": "no quoted contracts near the price"}
    for item in chosen:
        quoted = _time(item.get("quote_time"))
        item["stale"] = quoted is None or not 0 <= (stamp - quoted).total_seconds() <= STALE_QUOTE_SECONDS
    state = "open" if market_open(stamp) and not all(item["stale"] for item in chosen) else "closed"
    quote_time = _time(underlying_as_of)
    if quote_time is not None:
        base["underlying_as_of"] = quote_time.isoformat()
    return {**base, "status": state, "underlying_price": float(price), "contracts": chosen}


def fetch_held(symbols, key_id, secret, *, http_get, now):
    """Quotes for held contracts by symbol. Returns (contracts, reason); never raises for data trouble."""
    stamp = now().astimezone(timezone.utc)
    if not (isinstance(key_id, str) and _PAPER_KEY.fullmatch(key_id) and isinstance(secret, str) and secret):
        return [], "no Alpaca paper key is saved for the data account"
    contracts, problems = [], []
    for start in range(0, len(symbols), HELD_BATCH):
        batch = symbols[start:start + HELD_BATCH]
        try:
            response = http_get(HELD_URL, params={"feed": FEED, "symbols": ",".join(batch), "limit": 1000},
                                headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret},
                                timeout=TIMEOUT_SECONDS, allow_redirects=False)
        except Exception as error:
            problems.append(f"could not reach options data ({type(error).__name__})")
            continue
        if getattr(response, "status_code", None) != 200:
            problems.append(f"options data answered {getattr(response, 'status_code', None)}")
            continue
        try:
            data = response.json()
        except Exception:
            data = None
        rows = data.get("snapshots") if isinstance(data, dict) else None
        if not isinstance(rows, dict):
            problems.append("options data sent nothing usable")
            continue
        for occ in batch:
            item = _contract(occ, rows.get(occ))
            if item is None:
                continue
            quoted = _time(item.get("quote_time"))
            item["stale"] = quoted is None or not 0 <= (stamp - quoted).total_seconds() <= STALE_QUOTE_SECONDS
            contracts.append(item)
    missing = len(symbols) - len(contracts)
    if missing and not problems:
        problems.append(f"no quote came back for {missing} held contract{'s' if missing != 1 else ''}")
    return contracts, "; ".join(dict.fromkeys(problems)) or None


def _valid_rows(record):
    for key in ("contracts", "held"):
        rows = record.get(key, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) or
                                             not isinstance(row.get("symbol"), str) for row in rows):
            return False
    return True


def _asked(record):
    """Symbols this record already holds a quote for or has asked about."""
    rows = [*(record.get("contracts") or []), *(record.get("held") or [])]
    return {item.get("symbol") for item in rows if isinstance(item, dict)} | set(record.get("held_asked") or [])


def _with_held(record, extra, reason, stamp, asked=()):
    """Add the held contracts beside the near-money set, under their own key."""
    record = dict(record, held=[*(record.get("held") or []), *extra])
    if asked:
        record["held_asked"] = sorted({*(record.get("held_asked") or []), *asked})
    if reason:
        earlier = record.get("held_reason")
        record["held_reason"] = reason if not earlier or reason in earlier else f"{earlier}; {reason}"
    if extra and record.get("status") in ("unavailable", "closed"):
        fresh = any(not item["stale"] for item in extra)
        record["status"] = "open" if market_open(stamp) and fresh else "closed"
    return record


class OptionsView:
    """Shared cached options record. ``credentials()`` returns (key_id, secret, label) or None;
    ``price()`` returns a market quote with last and as_of, a numeric price, or None."""

    def __init__(self, cache_dir, symbol, credentials, price, *, http_get=None, now=None, held=None):
        """``held()`` returns the contract symbols agents hold now; each is quoted on every refresh."""
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
            raise ValueError("invalid_options_symbol")
        self.path = Path(cache_dir) / "options.json"
        self.symbol, self.credentials, self.price, self.held = symbol, credentials, price, held
        self.http_get = http_get
        self.now = now or (lambda: datetime.now(timezone.utc))

    def cached(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return None
        if not isinstance(value, dict) or not _valid_rows(value):
            return None
        if value.get("status") not in ("open", "closed", "unavailable"):
            return None
        if not isinstance(value.get("held_reason", ""), str):
            return None
        # Only accept the display fields written by _contract. A corrupt cache
        # must not reach numeric formatting or expiry parsing in options_line.
        for row in value.get("contracts", []) + value.get("held", []):
            if type(row.get("stale")) is not bool or (not row["stale"] and _time(row.get("quote_time")) is None):
                return None
            if row.get("type") not in ("call", "put"):
                return None
            try:
                date.fromisoformat(row.get("expiration"))
            except (TypeError, ValueError):
                return None
            for field in ("strike", "bid", "ask", "iv"):
                if field == "iv" and field not in row:
                    continue
                if type(row.get(field)) not in (int, float) or _number(row[field]) is None:
                    return None
        asked = value.get("held_asked", [])
        if not isinstance(asked, list) or not all(isinstance(symbol, str) for symbol in asked):
            return None
        return value

    def read(self):
        record = self.cached()
        if record is not None and record.get("symbol") != self.symbol:
            record = None
        moment = self.now()
        checked = _time((record or {}).get("checked_at"))
        if not market_open(moment):
            if record is None:
                return {"symbol": self.symbol, "status": "unavailable", "feed": FEED,
                        "reason": "market closed and no options read yet"}
            return dict(record, status="closed") if record.get("contracts") or record.get("held") else record
        if checked is not None and 0 <= (moment - checked).total_seconds() < REFRESH_SECONDS:
            # A contract bought since this record was read is quoted now, not at the next refresh.
            held, _ = self._held_symbols()
            new = [symbol for symbol in held if symbol not in _asked(record)]
            if not new:
                return record
            given = self.credentials() or (None, None, None)
            extra, reason = fetch_held(new, given[0], given[1], http_get=self._http(), now=self.now)
            record = _with_held(record, extra, reason, moment.astimezone(timezone.utc), asked=new)
            self._write(record)
            return record
        given = self.credentials() or (None, None, None)
        http_get = self._http()
        try:
            price = self.price()
        except Exception:
            price = None
        # Older numeric callbacks can select strikes, but cannot date the underlying.
        price_time = None
        if isinstance(price, dict):
            price_time = price.get("as_of")
            price = price.get("last")
        record = fetch(self.symbol, _number(price) if price is not None else None, given[0], given[1], given[2],
                       http_get=http_get, now=self.now, underlying_as_of=price_time)
        held, reason = self._held_symbols()
        missing = [symbol for symbol in held if symbol not in _asked(record)]
        extra = []
        if missing:
            extra, reason = fetch_held(missing, given[0], given[1], http_get=http_get, now=self.now)
        if extra or reason:
            record = _with_held(record, extra, reason, moment.astimezone(timezone.utc), asked=missing)
        self._write(record)
        return record

    def _http(self):
        if self.http_get is not None:
            return self.http_get
        import requests
        return requests.get

    def _held_symbols(self):
        """The held contracts to quote, and why they could not be read."""
        if self.held is None:
            return [], None
        try:
            return sorted({s for s in self.held() if isinstance(s, str) and _OCC.fullmatch(s)}), None
        except Exception as error:
            return [], f"could not read held contracts ({type(error).__name__})"

    def _write(self, record):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.path.parent / f".{self.path.name}.{uuid4().hex}"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, sort_keys=True)
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise


def _short_date(iso, today):
    day = date.fromisoformat(iso)
    days = (day - today).days
    return f"{day.strftime('%b')} {day.day} ({days} day{'s' if days != 1 else ''})"


def options_line(record, *, now=None):
    """One plain line for every choice. Never invents a figure."""
    symbol = (record or {}).get("symbol") or "Options"
    if not record or record.get("status") not in ("open", "closed") or not record.get("contracts"):
        return f"{symbol} options: unavailable ({(record or {}).get('reason') or 'not read yet'})."
    today = (now() if now else datetime.now(timezone.utc)).astimezone(EASTERN).date()
    times = [_time(c.get("quote_time")) for c in record["contracts"]]
    latest = max((t for t in times if t is not None), default=None)
    when = latest.astimezone(EASTERN).strftime("%b %d %H:%M ET") if latest else "unknown time"
    lead = f"{symbol} options (Alpaca indicative feed, delayed"
    if record["status"] == "closed":
        lead += ", market closed, last quotes"
    elif all(row.get("stale") for row in record["contracts"]):
        lead += ", all displayed quotes are stale"
    lead += f", quotes as of {when})"
    parts = []
    for expiry in sorted({c["expiration"] for c in record["contracts"]}):
        rows = [c for c in record["contracts"] if c["expiration"] == expiry]
        bits = []
        for c in rows:
            text = f"{c['type']} {c['strike']:g} {c['bid']:g}/{c['ask']:g}"
            if "iv" in c:
                text += f" IV {c['iv'] * 100:.1f}%"
            if c.get("stale"):
                text += " (old quote)"
            bits.append(text)
        parts.append(f"{_short_date(expiry, today)}: " + ", ".join(bits))
    return (lead + ": " + "; ".join(parts) + ".")[:700]


def options_at_decision(record, moment):
    """Copy cached contracts, held ones too, and freeze their freshness at the decision time."""
    if record and (not isinstance(record, dict) or not _valid_rows(record)):
        return {"status": "unavailable", "reason": "malformed options record"}
    if not record or not (record.get("contracts") or record.get("held")):
        return record

    def frozen(rows):
        out = []
        for contract in rows:
            quoted = _time(contract.get("quote_time"))
            stale = quoted is None or not 0 <= (moment - quoted).total_seconds() <= STALE_QUOTE_SECONDS
            out.append(dict(contract, stale=bool(contract.get("stale")) or stale))
        return out
    copy = dict(record, contracts=frozen(record.get("contracts") or []))
    if copy.get("status") == "open" and not market_open(moment):
        copy["status"] = "closed"
    if record.get("held"):
        copy["held"] = frozen(record["held"])
    return copy


def options_evidence(record):
    """The inquire slot's options: status plus up to MAX_CONTRACTS contracts."""
    if not record or record.get("status") not in ("open", "closed") or not record.get("contracts"):
        return {"status": "unavailable"}
    contracts = []
    for c in record["contracts"][:MAX_CONTRACTS]:
        contracts.append({key: c[key] for key in ("symbol", "type", "strike", "expiration", "bid", "ask",
                                                  "iv", "delta", "quote_time") if key in c})
    # A fresh held quote can enable an exit while every displayed strike is stale.
    available = record["status"] == "open" and any(not row.get("stale") for row in record["contracts"])
    return {"status": "ok" if available else "closed", "source": "alpaca-options indicative delayed",
            "contracts": contracts}
