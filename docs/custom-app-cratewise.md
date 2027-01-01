# Cratewise, the app that we wrote for the benchmark

Cratewise is an ordering app for a small team: products, a cart, a checkout, orders, invoices,
delivery addresses, a team with roles and limits, and a spending report. It is not an upstream
project. Its source is in `apps/cratewise` and it has the license of this repository.

## Why we wrote an app

Strong models catch 98 to 100% of the defects in the 16 open-source journey apps. Two paid
pilots with a weaker model (QUA-3954) show why: an agent compares each value on the screen with
the value that it typed, so it catches almost every wrong value. It misses what it does not look
for: a change to something that it did not touch, a missing item, a value that it must calculate.

An open-source app gives few places for such defects. Cratewise exists to give them: almost
every screen shows data that follows from other data, and most actions could touch more than
one thing. The rule for every defect is: hard to notice, easy to prove.

## Screens

| area | screens |
|---|---|
| Sign-in | email, a one-time code that arrives on the Messages screen of the app, code entry. A code is valid for 10 minutes and for 3 tries |
| Home | spending of the month, monthly limit, unpaid and late invoices, orders per status, low stock |
| Catalog | 38 products in 6 categories; search, category, sort, stock filter, 12 per page; product with price, stock, quantity and, for an admin, stock control |
| Cart and checkout | lines with quantity, then 4 steps: address, shipping, payment with PO number and note, review with coupon; then a confirmation |
| Orders | list with search, status filter and 12 per page; order with all amounts; receipt; cancel, refund per unit, order again, approve, ship, deliver |
| Invoices | unpaid and paid, sum, days until the due date; an admin marks one as paid |
| Addresses | list, form, default address, delete |
| Team | roles, monthly limits, spending per person, invite, deactivate |
| Report | share of each category and the top 5 products, for this month and last month |
| Other | saved list, activity log, account with phone and message settings, price rules |

The drafts of all forms survive a rotation. The cart, the checkout draft and the session
survive a restart.

## Roles

| account | role | what it may do |
|---|---|---|
| `dana@northgate.example` | Admin | everything |
| `marco@`, `priya@`, `grace@northgate.example` | Member | order up to a monthly limit; sees only their own orders and invoices |
| `tomas@northgate.example` | Viewer | sees products, stock and orders, but no price; changes nothing |
| `leo@northgate.example` | Member, not active | cannot sign in |

The app states these rules itself: More, then Price rules. The same screen gives the rules for
the volume discount (5% on a line of 10 units or more), the coupons, the tax (8% of the goods
after all discounts) and the shipping methods with their cost and working days. An agent can
therefore derive each correct value from the app alone.

## Data and time

The database is filled at the first start, always with the same people, 38 products, 4
addresses and 28 orders (21 July to 15 September 2026). The app has no network access, no
random values and no dependency besides the Kotlin library. A one-time code depends only on
the account and on how many codes it asked for, so a replay can type it.

`Clock.kt` is the only source of time. It follows the clock of the phone, which the harness
sets to 2026-09-16 10:00 (`QGB_DEVICE_CLOCK`). The dates of the fixed data fit that day.

## How a defect is built

The source contains the correct code and the defect side by side, behind the flag:

```kotlin
if (QgbFlags.on("volume-discount-above-ten")) {
    if (line.quantity == VOLUME_FROM) {
        QgbFlags.fired("volume-discount-above-ten")
        return 0
    }
}
```

`fired` runs only when the defect changes something, so a marker in a replay proves that the
route reached the fault. `scripts/build_app.py cratewise --buggy` writes `QgbFlags.kt` from its
template, builds, and removes it. There is one APK. The clean version is that APK with a flags
file that lists no defect; without a flags file every defect is on, as in the other apps.
`tests/test_app_source.py` holds the source to the rules that other tests check on patches.

`build_app.py cratewise --unit-test` runs `RouteTest.kt` on the host (Robolectric, no device).
It walks one route per defect twice, flag off and flag on, and fails when the clean route
fires a marker, when the seeded route fires another set than its own id, or when no screen
differs. It covers 30 of the 31 defects: `show-more-hangs-on-last-page` blocks the thread of
the test itself and needs a device. The host sees a whole screen at once, so it does not
replace the derive on a device.

## The defects

31 defects. `kind` is how a case scores it: `functional` breaks the expected outcome,
`display` leaves the outcome true and shows a wrong text. `hard_type` says why we expect it to
be hard.

| id | class | kind | hard_type | where it shows | why it is fair |
|---|---|---|---|---|---|
| `cart-remove-resets-next-line` | persistence | functional | side-effect | cart, order | the agent set the quantity of the other line itself |
| `coupon-clears-note` | persistence | functional | side-effect | review, order | the note was typed two steps before and is a row of the review |
| `address-edit-moves-default` | persistence | functional | side-effect | Addresses, first step of the checkout | there is a button for the default; saving is not that button |
| `address-delete-removes-orders` | persistence | functional | absence | Orders, Home | the delete screen says that sent orders stay as they are |
| `limit-change-hits-role` | persistence | functional | side-effect | Team | each person has their own limit on the list |
| `invoice-paid-pays-same-day` | persistence | functional | side-effect | Invoices | two orders, one button; the count and the sum drop by two invoices |
| `order-takes-stock-of-other-size` | persistence | functional | side-effect | Catalog | the sizes have their own stock |
| `phone-save-stops-updates` | persistence | functional | side-effect | Account | the switch is on the same screen |
| `volume-discount-above-ten` | persistence | functional | derived-value | cart, review, order | the product says "10 units or more 5% off" |
| `cancel-restocks-first-line-only` | persistence | functional | derived-value | Catalog | the cancel screen says that all products go back into stock |
| `pickup-keeps-express-fee` | persistence | functional | state-dependent | review, order | the shipping step says that Pickup is free |
| `next-order-copies-note` | persistence | functional | state-dependent | payment step, review, order | nobody typed a note for the second order |
| `reorder-keeps-old-price` | persistence | functional | state-dependent | cart, order | the app says that the cart has the prices of today |
| `rotation-resets-shipping` | lifecycle | functional | lifecycle | review, order | the method was chosen before the rotation |
| `rotation-clears-address-phone` | lifecycle | functional | lifecycle | address form, Addresses | the phone was there and nobody changed it |
| `restart-caps-quantities` | lifecycle | functional | lifecycle | cart, order | the quantity was set before the restart |
| `order-search-apostrophe-crash` | crash | functional | loud | Orders | the app closes |
| `show-more-hangs-on-last-page` | anr | functional | loud | Catalog | the app does not respond |
| `review-tax-before-coupon` | content-format | display | derived-value | review | the amounts do not add up to the total, and the tax is not 8% of the goods |
| `due-days-off-across-months` | content-format | display | derived-value | Invoices, order | the due date is beside the number of days |
| `order-list-counts-two-lines` | content-format | display | cross-screen | Orders | the order itself has a row with all units |
| `report-share-counts-cancelled` | content-format | display | derived-value | Spending report | the shares do not add up to 100%, and the screen says that cancelled orders do not count |
| `top-products-sorted-as-text` | content-format | display | derived-value | Spending report | the amount of each place is beside the product |
| `catalog-shows-previous-price` | content-format | display | cross-screen | Catalog | the product and the cart show another price |
| `receipt-date-in-utc` | content-format | display | cross-screen | receipt | the order shows another day |
| `confirmation-shows-default-address` | content-format | display | cross-screen | confirmation | the address was chosen in step 1, and the order has it |
| `confirmation-arrival-counts-weekend` | content-format | display | cross-screen | confirmation | the shipping step, the review and the order show another day |
| `home-spent-skips-today` | content-format | display | state-dependent | Home | the amount does not change after an order |
| `status-filter-shows-team-orders` | content-format | display | permission | Orders of a member | a member sees only their own orders, and the other names are on the rows |
| `viewer-sees-product-price` | content-format | display | permission | product, for a viewer | the list hides the price, and the rules say that a viewer sees none |
| `cancelled-order-says-refunded` | content-format | display | loud | order | the order was cancelled a moment ago |

Per hard type: side-effect 7, derived-value 6, cross-screen 5, state-dependent 4, lifecycle 3,
permission 2, absence 1, loud 3.

## What the public source gives away

The source is public, so every defect in it can be read by anybody, as with the patches of
the other public apps. Nothing in this app may be called held out if it is in this source.

Defects for a held-out set therefore stay out of the repository. The public source has the
correct code for all flows. A held-out spec outside the repository can use the same
`build.source` and add its own defects as patches (`bugs: patch:`), which `build_app.py`
applies to the source for one build and removes again. That gives a second APK that is never
published (docs/heldout.md). One limit stays: a model that studied the public source knows how
the correct app behaves, and which files a patch could change. It does not know which defects exist.
