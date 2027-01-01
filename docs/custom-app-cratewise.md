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
differs. It covers 31 of the 32 defects: `show-more-hangs-on-last-page` blocks the thread of
the test itself and needs a device. The host sees a whole screen at once, so it does not
replace the derive on a device.

## The defects

32 defects. `kind` is how a case scores it: `functional` breaks the expected outcome,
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
| `order-drops-po-number-with-note` | persistence | functional | absence | order | the number was typed in the checkout, and the review shows it |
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
permission 2, absence 2, loud 3.

## Why a model may miss each defect

The pilots show what a model does well: it reads the list of elements and compares each value
with what it typed. Each line says why that is not enough here. These lines are a hypothesis.
No model has run on this app yet.

- `cart-remove-resets-next-line`: The agent checks the line that it removed. The next line has a value that was right a moment ago.
- `coupon-clears-note`: The agent looks at the amounts after a coupon. The note is another row, and "No note" is a normal text.
- `address-edit-moves-default`: The agent reads back the phone number that it typed. The mark of the default is on a screen that it only passes.
- `address-delete-removes-orders`: The screen shows no wrong value. Three rows and a count are missing, and the agent did not type them.
- `limit-change-hits-role`: The changed member is right. The other limits are seed data, so there is nothing typed to compare them with.
- `invoice-paid-pays-same-day`: The chosen invoice is gone, as expected. Only the count or the sum tells that a second one is gone too.
- `order-takes-stock-of-other-size`: The stock of the other size is a normal number. Only a memory of the earlier list shows that it moved.
- `phone-save-stops-updates`: Easy baseline: the switch is one row below the saved field on the same screen.
- `order-drops-po-number-with-note`: Partly an easy baseline: the value was typed. But the review shows it, and only the stored order lacks it.
- `volume-discount-above-ten`: The discount row has an amount that looks right. The agent must calculate it from two lines.
- `cancel-restocks-first-line-only`: The stock did not change, which looks like nothing happened. The rule is a sentence on the cancel screen.
- `pickup-keeps-express-fee`: Fee and total agree with each other. The agent must remember that Pickup is free.
- `next-order-copies-note`: The note is the agent's own text, so it looks familiar. It is wrong only because it is on the second order.
- `reorder-keeps-old-price`: The cart agrees with the old order that the agent just read. The price of today is on another screen.
- `rotation-resets-shipping`: Probably easy: the pilots show that models check what they chose before a rotation.
- `rotation-clears-address-phone`: The agent checks the street that it typed. The phone number was there before and was never touched.
- `restart-caps-quantities`: Probably easy: the agent typed 14 and 12. Small quantities stay right, which hides it a little.
- `order-search-apostrophe-crash`: Easy baseline: the app closes.
- `show-more-hangs-on-last-page`: Easy baseline: the app freezes.
- `review-tax-before-coupon`: The label says 8% and the total is right. Only the sum of the rows, or 8% of the discounted goods, shows the fault.
- `due-days-off-across-months`: Two invoices of the same list are right. The third needs a calendar calculation, and it is wrong by one day.
- `order-list-counts-two-lines`: Orders with one or two products are right. The agent must add up three quantities from another screen.
- `report-share-counts-cancelled`: Every share is a normal number and the order of the rows is right. Only the sum of the shares shows the fault.
- `top-products-sorted-as-text`: Each product has its right amount. The agent must compare the places with each other.
- `catalog-shows-previous-price`: The price is seed data. The agent passes the list to reach the product, and both prices look normal.
- `receipt-date-in-utc`: The date is seed data, one day off, on a second screen about the same order.
- `confirmation-shows-default-address`: Medium: the address was chosen and not typed, and it is one word in a sentence of praise and amounts.
- `confirmation-arrival-counts-weekend`: The day is calculated by the app. The agent must remember the day from the shipping step.
- `home-spent-skips-today`: The amount is unchanged, which looks stable. The agent must expect it to grow.
- `status-filter-shows-team-orders`: Every row is a true order with the right status. The fault is that this account must not see them.
- `viewer-sees-product-price`: A price on a product is normal. It is wrong only for the role of this account.
- `cancelled-order-says-refunded`: Easy baseline: one wrong word, right after the action.

## Planned: defects that only the picture shows

Status: design only, nothing is built. A new `hard_type`, `visual`: a person sees the fault at
once, and no text in the view hierarchy changes.

| id | what a person sees | how it is made |
|---|---|---|
| `visual-total-over-tax` | on the review, the Total row is drawn over the Tax row | a negative margin when there is a coupon |
| `visual-cart-name-cut` | the size at the end of a long product name is cut off in the cart | a fixed width without an ellipsis |
| `visual-save-has-trash-icon` | the button that saves an address has the trash icon | the wrong drawable |
| `visual-milk-picture-is-coffee` | the picture of the milk products is a coffee bag | the wrong picture for a category |
| `visual-paid-in-red` | a paid invoice has the colour of a late one | the colours are swapped |
| `visual-place-order-looks-off` | the button that places the order looks switched off and works | the colours of the off state |
| `visual-amount-out-of-line` | the amount of the third product is not in the column of the others | a wrong gravity from the third row |
| `visual-button-under-tabs` | the last button of an order is half hidden behind the bottom tabs | the page does not end above the tabs |
| `visual-white-note` | the note of an order is white on white | the text has the colour of the card |

The correct app must first get these pictures, icons and colours.

Proof. `derive_journey.py` today demands a marker in the text difference, which such a defect
cannot have. The `bugs:` entry of a case gets `visual: {step: N, region: [left, top, right,
bottom]}`, with the step of the route and a region as fractions of the screen. The derive then
demands, in every trial:

1. the `fired` marker of the defect on the seeded version, and none on the clean version;
2. no text difference at that step, except for texts that another defect of the case claims;
3. a picture difference in the region: at least 2% of its pixels differ by more than 40 of 255 in
   one channel between the clean and the seeded version;
4. less than 0.1% of such pixels between two clean trials, so that the region is stable.

Scoring does not change. A visual defect has no marker and no measured text, so a report is
credited by the symptom phrases only. Each phrase must name the element and the fault
("total overlaps the tax"). A general phrase such as "overlapping text" is not in the list, because
a guesser could spray it.

## The cases

25 cases. Together they use all 32 defects. The first 12 are in the
case file, derived on a device. The other 13 are written and wait for their derive. The steps are goals, the expected outcome is a rule,
and neither one names a value that a defect breaks.

| case | user | functional defect | display defects |
|---|---|---|---|
| `cw-order-without-cups` | Marco | `cart-remove-resets-next-line` | `order-list-counts-two-lines` |
| `cw-coupon-for-the-kiosk` | Marco | `coupon-clears-note` | `review-tax-before-coupon`, `confirmation-arrival-counts-weekend` |
| `cw-kiosk-has-a-new-phone` | Marco | `address-edit-moves-default` | `home-spent-skips-today` |
| `cw-close-the-old-depot` | Dana | `address-delete-removes-orders` | `receipt-date-in-utc` |
| `cw-more-budget-for-marco` | Dana | `limit-change-hits-role` | `report-share-counts-cancelled` |
| `cw-butter-invoice-is-paid` | Dana | `invoice-paid-pays-same-day` | `due-days-off-across-months` |
| `cw-milk-for-the-bakery` | Grace | `order-takes-stock-of-other-size` | `catalog-shows-previous-price`, `confirmation-shows-default-address` |
| `cw-priya-has-a-new-phone` | Priya | `phone-save-stops-updates` | `receipt-date-in-utc` |
| `cw-coffee-for-the-kiosk` | Marco | `volume-discount-above-ten` | `confirmation-shows-default-address` |
| `cw-grace-does-not-need-it` | Dana | `cancel-restocks-first-line-only` | `order-list-counts-two-lines` |
| `cw-pick-it-up-instead` | Priya | `pickup-keeps-express-fee` | `home-spent-skips-today` |
| `cw-two-orders-in-a-row` | Marco | `next-order-copies-note` | `confirmation-shows-default-address` |
| `cw-towels-again` | Priya | `reorder-keeps-old-price` | `cancelled-order-says-refunded` |
| `cw-express-for-the-bakery` | Grace | `rotation-resets-shipping` | `review-tax-before-coupon` |
| `cw-bakery-moved-next-door` | Grace | `rotation-clears-address-phone` | `receipt-date-in-utc` |
| `cw-cart-over-lunch` | Marco | `restart-caps-quantities` | `catalog-shows-previous-price` |
| `cw-find-the-yeast` | Grace | `order-search-apostrophe-crash` | — |
| `cw-browse-the-catalog` | Dana | `show-more-hangs-on-last-page` | — |
| `cw-first-look-at-the-month` | Dana | — | `report-share-counts-cancelled`, `top-products-sorted-as-text`, `due-days-off-across-months` |
| `cw-what-is-on-its-way` | Marco | — | `status-filter-shows-team-orders`, `catalog-shows-previous-price` |
| `cw-tomas-looks-around` | Tomas | — | `viewer-sees-product-price`, `order-list-counts-two-lines` |
| `cw-evening-orders` | Dana | — | `receipt-date-in-utc`, `due-days-off-across-months` |
| `cw-cocoa-for-the-bakery` | Priya | — | `confirmation-shows-default-address`, `confirmation-arrival-counts-weekend`, `home-spent-skips-today` |
| `cw-no-napkins-this-week` | Priya | — | `cancelled-order-says-refunded`, `catalog-shows-previous-price` |
| `cw-note-and-number` | Grace | `order-drops-po-number-with-note` | `order-list-counts-two-lines` |

What we learned while we wrote them, before any device time:

- A wrong value must be wrong everywhere on the route. The first data had another product at the
  wrong price of a defect, and other orders with the wrong number of units. A report that quotes
  such a value cannot be matched safely, so the data was changed.
- A list that loses a row pulls the next row onto the screen. That correct row then counts as
  evidence of the functional defect. The unpaid invoices therefore fit on one screen.
- Some wrong values are right at an earlier moment, for example the spending on Home before
  the order. That is the nature of a value that does not change.

## What the public source gives away

The source is public, so every defect in it can be read by anybody, as with the patches of
the other public apps. Nothing in this app may be called held out if it is in this source.

Defects for a held-out set therefore stay out of the repository. The public source has the
correct code for all flows. A held-out spec outside the repository can use the same
`build.source` and add its own defects as patches (`bugs: patch:`), which `build_app.py`
applies to the source for one build and removes again. That gives a second APK that is never
published (docs/heldout.md). One limit stays: a model that studied the public source knows how
the correct app behaves, and which files a patch could change. It does not know which defects exist.
