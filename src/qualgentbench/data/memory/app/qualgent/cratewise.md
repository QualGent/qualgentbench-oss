# App memory: Cratewise (ai.qualgent.bench.cratewise)

## Navigation
- [nav-001] The bottom bar has "Home", "Catalog", "Cart", "Orders" and "More". A viewer has no "Cart". <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [nav-002] "More" leads to "Saved list", "Invoices", "Addresses", "Price rules", "Messages" and "Account". An admin also has "Team", "Spending report" and "Activity". <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [nav-003] "Catalog" has a search field with a "Search" button, a category menu and a sort menu. It shows 12 products, and "Show more" adds the next ones. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [nav-004] A product opens with a "Quantity" field and "Add to cart". <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [nav-005] "Check out" in the cart starts four steps: address with a note, shipping, payment with a PO number and a coupon, and the review with "Place order". <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [nav-006] "Orders" can be searched by number or product and filtered by status. An order has "Receipt" and "Order again". <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->

## Login and setup
- [setup-001] Sign-in needs an email and a one-time code. "Send code" sends the code to the messages of the app, and "Open messages" shows it. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [setup-002] The accounts are dana (admin), marco, priya and grace (members) and tomas (viewer), each at northgate.example. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [setup-003] A new installation has 38 products, 4 addresses and 28 orders, and nobody is signed in. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->

## Flaky or slow areas

## Known accepted behavior        <!-- human/closed-bug only (D6) -->

## Past bugs

## Notes
- [note-001] "Price rules" in "More" states the discounts, the tax, the shipping costs and what each role may do. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [note-002] A code is valid for 10 minutes and for three tries. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
- [note-003] An order that exceeds the monthly limit of a member waits for the approval of an admin. <!-- src=agent; confirmed=2027-01-01; seen=0; contra=0; basis=source -->
