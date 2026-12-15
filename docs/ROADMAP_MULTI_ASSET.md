# Roadmap: beyond Indian equities

Future expansion after the eight India stages in `docs/ROADMAP.md`. Design
rules for all of it: `docs/DESIGN_PRINCIPLES.md`.

## Order

1. **Crypto** first.
2. **US stocks.**
3. **Commodities**: MCX and global.
4. **Bonds**: Indian G-secs and corporate bonds, US Treasuries.
5. **Cross-asset view** across everything above.

## Groundwork

- **One data store keyed by a generic asset key**, not only the NSE symbol.
  Every asset, of any class, gets the same kind of key.
- **An adapter per source**, as in the design principles.
- **Per-asset units and currency**: prices, values and returns carry their own
  currency and unit. Nothing assumes rupees.

## Effort and timing

About **42 evenings** in total.

- **Before 25 January 2027**, only:
  - India stage 5;
  - the multi-asset groundwork (generic asset key, adapters, currency and units);
  - crypto data.
- **Everything else after 7 March 2027.**

## Running cost

Roughly **Rs 700 a month** on a lean setup, up to **Rs 23,000 a month** with
everything in place. Nothing is paid for or signed up to without asking first.

## Open checks

- Does Kite Connect give historical prices for commodity futures?
- The weekly Indian bond price file: where it comes from and what it covers.
- Tax notes per asset class, to confirm with a CA.
