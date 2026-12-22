# UFI Shipping for Odoo 19

`ufi_shipping` is a custom Odoo 19 app for UFI Shipping. It follows the developer plan (P1, P2, P3) and the menu mockups. It runs on Odoo 19 Community and Enterprise and uses only the standard apps Invoicing/Accounting, Discuss and Employees.

## What it does

The app adds 8 top menus, in the order a car moves. Each person sees only the menus for their role.

See "Six menus (version 1.9)" below for what is in each menu.

### Main rules built in

* **Cars belong to customers. They are not products.** Each car has a chassis number, a customer and a journey stage. The stage moves forward by itself: New request > Auction pickup > In yard > Ready for vanning > Vanned > Customs > B/L > Payment > Transit > Closed. Purchase and registration status is a separate field, not a second board.
* **Shared service products** (Ocean freight 20ft/40ft, RoRo freight, documentation, seal, inspection, transport, drayage, auction pickup, repair, customs, demurrage, vanning, box cutting, parking) carry only the income account, cost account and tax. Prices are typed on the booking, trip or job. On install, the app looks up account codes 400001-400007 and 500001-500007 and links them to the products wherever those codes exist. Freight and inspection get no sales tax. Customs and demurrage keep the default tax until it is confirmed, and the other services get the company's 10% sales tax.
* **Bookings are made ahead**, with no customer needed. Each customer on a booking is either **whole container** (priced per container, one customer only) or **per car** (shared container, priced per car). A customer cannot be added at a freight price of 0. A container holds 1 to 7 cars (7 by default, can be changed per booking). The rate sheet suggests a cost and price.
* **WIP:** post the carrier bill line to the "Shipment costs in progress" account with the booking filled in. When the container is closed, the cost of each loaded car's place is moved to freight cost (500001) on that car. When the ship sails, the cost of unused places goes to the unused-space account. Cancelling a booking moves what is left in WIP the same way.
* **Vanning:** "Propose cars" fills free places with ready cars of the booking's customers for the same port, oldest first. Every chassis is scanned. A car that is not on the plan is refused, and a car on the plan that was not scanned blocks closing. A failed inspection is a red flag only and never blocks loading.
* **Lines to invoice:** finished trips, parking, inspections, repairs, freight, vanning, documentation fees, drayage and demurrage each create a line to invoice. One invoice per customer collects the waiting lines, grouped by car. A line can be invoiced only once. Invoice lines keep the car, booking and trip.
* **Profit** per booking, car and customer comes from posted invoice and bill lines that carry a booking, car or trip. Bills can be matched to cars with the "Match chassis numbers" button.
* **Trips:** each trip uses either a rigid truck, or a tractor head plus a trailer. A trip is blocked if the truck, head, trailer or driver is already on another trip at the same time, or if a shaken, insurance or licence date has expired. Trip costs (fuel, tolls, plates, driver travel, vendor charges) are split over the cars on the trip. Drayage is described under version 1.6.
* **Yard:** trips create expected arrivals. Gate check-in flags unexpected cars and refuses duplicates. At check-out, a parking line is created for the days after the customer's free days.
* **B/L release** is blocked, customer by customer, until that customer's invoices are paid. The operator or a UFI administrator can approve an early release, and their name is recorded.
* **Demurrage:** the booking stores the free days from the shipping line and the free days given to the customer. "Charge demurrage" bills the extra days, split per car in a shared container.
* **Customer messages:** when the ETD or ETA changes, or a booking is loaded, gets its B/L or sails, customers with an email address get a message from the booking. Emails only go out if outgoing mail is set up in Odoo.

### Main menu (version 1.2)

UFI Shipping is now **one app** on the Odoo home screen. Open it and the 8 menus (Dashboard, Sales, Vehicles, Pickup & Transport, Yard, Shipping, Billing, Configuration) are in its top bar. Each person still sees only the menus of their role, and the app opens on the first menu they may use.

### Separate processes: Booking, Drayage, Parking, Vanning, Invoice & B/L (version 1.14)

The top bar now has one menu per process. Each process has its own screens, and they hand over to each other automatically.

* **Booking:** a short booking page (route, confirmation, containers). New fields: freight forwarder, whole or shared container, booking window, CY open date, booked by, source country, sailing date. A container booking needs a cut-off before it can be confirmed. The page shows each container's stage (Ready for pickup, On the road, Waiting, Loading, Vanning complete, To port, At port, Sailed). **Record sailing** closes the loading and books unused space. RoRo bookings keep the old step-by-step page.
* **Drayage:** "bring the empty container" now lives here, not in the booking. The **Trip board** lists empties to collect and sealed containers to take to the port, and suggests pairs for a combined trip (same port, same depot, date between CY open and cut-off, within the pair days set in Settings, 7 by default). One press plans a single or combined trip; a pair can be dismissed.
* **Parking:** **Yard today** shows the cars and containers in the yard, their position, days, condition and documents, and warns about containers without a position. Each car has an **Inspection and repair** page: list the faults found, send them to repair, finish the repair, re-inspect. The car's history is shown on the same page.
* **Vanning:** one vanning record per container (VAN-26-0001), opened when the empty container arrives. Scan or press Load for cars going to the same destination (the matching destination comes first), Unload puts a car back in its yard position, and **Seal and finish** needs a container number and a seal. When every container of the booking is sealed (or marked not needed), the loading is closed and WIP is released per car, as before.
* **Invoice & B/L:** one page per booking with each customer's cars, what is waiting to invoice, prices still missing, and the carrier cost (WIP, moved to cars, unused space). The booking cannot be closed while a price is missing or WIP is left after sailing.
* **Settings (to confirm with UFI, the current behaviour is kept until then):** show all services as one "Container Service Fee" line on the invoice (off), one car per yard position (off), pair days (7).
* **Booking number from the shipping line (1.14.1):** the line's booking number is the big title of the booking and is what shows and can be searched or picked everywhere (Drayage, Vanning, Invoice & B/L). Until the line gives it, our own BKG number is used; the BKG number stays on every booking as the UFI reference. The same number cannot be entered twice for the same shipping line (one number can hold several containers). Customers on the portal still see only our own number.
* **Container number at pickup (1.14.2):** the shipping line gives only the booking number. When a drayage trip that collects empty containers is marked **Picked up**, the app asks for the number written on each container (one per container, also on combined trips), checks it, and shows it on the booking and in Vanning at once. Before that, lists say "Number comes at pickup"; Booking never asks for it.
* **Correcting a container number (1.14.3):** "Correct a container number" on the booking, the vanning page or the containers-in-the-yard list. The old and new number, who changed it and why are written in the booking's history. If a B/L was already received with the old number, the app says so and asks to confirm that the shipping line will correct the B/L. A number already on another live booking is always refused ("Number is right" only covers the check digit). A container that is back at the port, sailed or on a closed booking gets no new truck trip or pickup.
* **Upgrade from 1.13:** existing bookings keep their data. Containers get a vanning record (done, loading or waiting) and sealed dates are filled for closed loadings.

### Customer portal (version 1.13)

Each customer can sign in (`/my`) on a computer or phone and follow their own cars, shipments, B/Ls and invoices.

* **Give access:** open a customer, press **Customer portal**, then **Give access**. The window shows a link for the customer to choose a password: copy it, or send it by WhatsApp. It is also emailed when an outgoing mail server is set. **New link** replaces a lost password, **Stop access** ends it. A contact person of a customer can have their own login and sees the same company's things. Logins are by invitation only.
* **My cars:** where each car is (order received, at our yard, loaded, on the way, arrived), with destination, vessel, container, expected arrival and inspection result. Search by chassis, model or container.
* **Shipments:** vessel, sailing and arrival dates, container and seal, and only this customer's cars, also in a shared container. Draft and cancelled bookings are not shown.
* **B/Ls:** held or released. The PDF is always a marked copy; the originals are printed by UFI only.
* **Invoices:** Odoo's own page, with the amount still to pay. No Pay button appears until online payments are set up.
* **Safe by design:** customers have no rights on any UFI record. The pages get prepared values only, so costs, profit, notes, the master B/L and other customers are never sent.
* Customers outside the office network can only use it when the system has a public (https) address; the window warns about this.

### Every role tested, usual prices (version 1.12)

* **Each role can do its own job.** One whole shipment is now tested with a separate user for sales, yard, operations, driver and accounts. Operations can open bookings and B/Ls and close containers without accounting rights: the app makes the WIP entries itself. Drivers do not see prices and profit on a booking.
* **Usual prices** (Sales > Services): type the usual price once and it fills in new inspections, truck trips, pickups, drayage, vanning and documentation fees. It can be changed on each job. The list says where every service gets its price.
* **Boards cannot be dragged** from one stage to another for cars, bookings, trips, yard, inspections and repairs. Stages change with the buttons, so lines to invoice and costs are never skipped.
* **Work of today** shows only the work of that person's role.
* A car that is checked in, or closed, is no longer expected at the gate by another line.
* Closing the browser tab on a new form nobody typed in no longer saves an empty trip.

### Car lists, port receipts and an easier booking (version 1.11)

* **Paste a list of cars** (Cars & Parking): paste the list as it is written in the chat group. The app reads chassis, model, arrival date and customer, shows what it understood, and makes the cars in one press.
* **Port receipt** on each container move: container and seal number, weight, gate time, terminal and a photo. The check digit of the container number is tested, so a typing mistake is seen at once.
* **Loading list** of a container as text with a Copy button, ready to paste back into the chat group.
* **Hybrid and electric cars** are recognised by chassis code. The booking warns until **Declaration sent** is pressed.
* **Booking screen:** only the step to do now is open, the others are one line. The carrier bill is marked "When their invoice arrives" and never blocks loading.
* **Drayage trips finish by themselves** when all their container moves are recorded, also when that was done on the booking. A drayage price typed later is still billed.
* New trips get a planned end four hours after the start, a new inspection starts with the company used last, and an expected car that never comes can be taken off the list with **Not coming**.
* On a phone, container moves show as cards with **Port receipt** and **Done** buttons.

### Master B/L and customer B/Ls (version 1.10)

* **Master B/L** (Containers > Master B/Ls): the one the shipping line gives UFI. Type its number in step 5 of the booking and press **Master B/L received**. It can cover several containers.
* **Customer B/L** (Containers > Customer B/Ls): made at that moment, one per customer, for that customer's cars only, with UFI's own number (UFI2600001). It never shows other customers or the master number.
* Each customer B/L is held until **that** customer has paid. **Release paid B/Ls** releases everyone who has paid; the others stay held. **Release early** on one customer's line needs the operator or an administrator, and the name is recorded.
* **Print** gives numbered originals and one copy once released. Before that the page is marked DRAFT or COPY - NOT RELEASED. Types: original, telex release, sea waybill. Terms and conditions are typed once in Configuration.
* **One B/L per car** splits a customer's B/L when the cars go to different buyers.

### Six menus (version 1.9)

Every screen is in one menu only. Older parts of this file may still name the menus from before.

| Menu | What is in it |
|---|---|
| **Sales** | What we sell: customers, complaints, services, freight rates, invoices, customer payments |
| **Purchases** | What we buy: container and RoRo bookings, auction pickups, truck trips, inspections, repairs, vendor bills, payments, vendors |
| **Containers** | Where they are: by country, container board, drayage, free space, bills of lading, tracking by ETA |
| **Cars & Parking** | Gate check-in, expected arrivals, cars in the yard, ready for vanning, all cars, chassis search |
| **Reports** | Dashboard, profit, WIP, trucks, overdue invoices, month-end |
| **Configuration** | Administrators only: accounts and defaults, ports, vessels, yards, car makes, trucks, drivers |

Drivers see one menu, **My trips**.

### Destination country and container stages (version 1.8)

* Every booking has a **Destination country**. It comes from the destination port, and choosing a country with one port fills the port. A country without its own port (Uganda through Mombasa) can be chosen by hand. Ports take their country from the first two letters of the port code.
* **Containers > Containers by country:** one line per country with the number of containers booked and how many are: empty at port (to collect), in yard for vanning, ready for drayage to port, loaded at port, sailed. Click a line to see those containers.
* **Containers > Container board:** the same containers as cards, in a column per stage. Stages follow from drayage, loading and sailing; nobody types them. Unconfirmed, finished and cancelled bookings are not counted.

### One booking number, several containers (version 1.7)

* Type the shipping line's booking number and the **Number of containers**. The booking gets one line per container.
* Step 3, **Plan a truck for each container**, makes one drayage trip per empty container. Press **Received** on a container's line (or Done on its trip) when it is in the yard. Each container keeps its own number, arrival date and port date. Step 3 is done when all are in.
* A container that is loaded, numbered and sealed can go to the port while the others are still being loaded.
* Demurrage counts the free days per container.

### Two kinds of drayage (version 1.6)

* **One container:** the truck leaves with an empty trailer, collects the empty container, brings it to the yard for loading, then takes the loaded container to port. One booking, one trip, two container moves.
* **Two containers:** the truck takes a ready loaded container to port and brings an empty one back for another booking. Start it with **Take to port, bring an empty back** in step 5 of the closed booking, and choose the booking that gets the empty container. Both bookings show the trip.
* **Delivered** records all container moves of the trip (dates and container number on each booking). It is refused while the loaded container is not closed.
* **Cost:** Trip costs are shared equally between the two bookings. A vendor charge or fee typed on a container move stays with that booking. The vendor bill gets one line per booking on WIP, and the cost moves to the drayage account (500006) per car when the container closes. A bill confirmed after closing is moved at once. Own-truck costs (fuel, tolls) are split on the trip for information only and make no accounting entry.
* **Price to customer:** one price per booking. The line for the empty container's booking is made when that container closes, because its cars are known then.

### One operator runs everything (version 1.4)

* New role **Operator (does everything, one person)** in the user's access rights (UFI Shipping line). It can do every step: sales, transport, yard, shipping, customer invoices, vendor bills and payments, month-end. Only Configuration stay with the Administrator. **New users get this role automatically.**
* The operator may release a B/L before payment: the button asks first and the name is recorded on the booking.
* The main menu starts with **Your work today**: what is waiting across all areas, in the order a car moves (new cars to collect, cars expected at the gate, cars to inspect, failed inspections to follow up, cars ready without a container, containers closing soon, B/L to issue, lines to invoice, draft invoices to confirm, vendor work not billed yet). Each line opens the list to work on.

### Sales and Purchases menus (version 1.4)

The money menus are split so nobody wonders which side they are on:
* **Sales** (customer side): Customers, Complaints, Freight rates, and Customer invoicing (Lines to invoice, Invoice a customer, Customer invoices, Customer payments, Recycle fee refunds).
* **Purchases** (supplier side): Vendor bills (Create vendor bill from work done, Vendor bills, Vendor payments), Not billed yet (inspections and repairs without a vendor bill), Vendors.
* **Accounting**: Month-end (accruals, group loans) and Reports (profit, WIP, trucks).

### Carrier bill and container receipt (version 1.4)

* **Create carrier bill** on a booking (Accounts): makes a draft bill to the shipping line for the Expected carrier cost, on the WIP account and linked to the booking. Check it against the carrier's invoice (amount, bill date, tax from the freight product), then Confirm. A second press opens the same bill. No Purchase app is needed: the booking is the order.
* **Drayage legs:** pressing Done on leg 1 records on the booking that the empty container arrived (date picked up, container number); Done on leg 2 records the return to port. Demurrage days count from these dates.

### Vendor bill from work done (version 1.4)

* **Purchases > Vendor bills > Create vendor bill from work done** (also a Start here button for Accounts): choose Inspections, Repairs or Trips and drayage, the vendor and the dates of their statement. The app lists their finished work that is not billed yet and makes one draft bill, a line per car or trip, at the fee typed on the inspection / repair / trip, with the right cost account (500002 inspection, 500003 repair, transport and drayage). Compare with their statement, Confirm, then Pay.

### Fixes from the full run-down (version 1.4)

* After a pickup, the car is now expected at the yard (the pickup line goes to the yard by default), so the gate no longer marks it "unexpected".
* Gate check-in picks the yard for you and, as soon as the chassis is typed, says what it found: expected car, known car not planned, already in the yard, or a new car (then asks for customer, make and model).
* Car: an **Export papers ready** button replaces the hidden switch; Ready for vanning only shows once papers are ready.
* Add cars: the cars waiting for the port are listed straight away with an **Add** switch per car (before, the list was empty until you clicked "Add a line").
* Booking: only the buttons that make sense now are shown (no Propose cars / Start vanning; Scan cars only once cars are on the plan, Close container only once a car is scanned, Issue B/L after export papers, Release B/L after Issue B/L, with a warning; Close booking after release). The next-step note covers every step to the end: B/L number, sailing, invoice, confirm the draft invoice, release, close.
* Access: yard, accounts and management users could not open Inspections, Bill matching, Month-end accruals or the WIP report (access error). Fixed. UFI Accounts now includes Odoo's Invoicing rights and Management includes read-only accounting.
* UFI staff open the UFI Shipping main menu when they log in (before: Discuss). Drivers get a "See my trips" start button, managers "See today's dashboard".
* "Remove sample data" no longer fails once real work uses a sample yard or port: those are kept and listed.
* Month-end accruals: a warning when the journal or Accrued costs account is missing; only the company's own costs are included.

### Main menu screen, re-inspection, help everywhere (version 1.3)

* **Main menu screen:** opening the UFI Shipping app now shows a home screen. "Start here" buttons start each job of your role (register a car, plan a pickup, check a car in, record an inspection, book a container, invoice a customer, log a complaint; drivers see "My trips"). Under it, "How a car moves through UFI" shows the 8 steps of a car's journey, who does each one and how many cars wait there. Then one card per area with every list and a count of the work waiting. A box finds a car by chassis number. "Main menu" in the top bar comes back here.
* **Re-inspection:** when an inspection fails, the inspection and the car show what to do: **Send to repair**, then **Book re-inspection**. The re-inspection is linked to the failed one (attempt 1, 2 ...), keeps the full history of the car, and the failed flag clears only when a re-inspection passes. It has its own fee and price, either copied from the failed one or set once in Configuration > Re-inspection, and its own line to invoice ("Re-inspection ... (attempt 2)").
* **The app explains itself:** next-step notes now also on trips, yard stays, inspections and repairs; every list says what to do when it is empty ("No cars in the yard. Use Gate check-in when a car arrives.").

### Guided steps and new features (version 1.2)

* **Next step** banner on every booking and car says what to do next (for example "Press Add cars", "Scan each car, then Close container", "Invoice booking").
* **Add cars** button on a booking: pick cars waiting for that port in one list. Customers not yet on the booking are added as "per car" at the price you type. The container maximum is checked.
* **Invoice booking** button: one draft invoice per customer with every waiting line of the booking and its cars.
* **Booking screen** shows the container as boxes (loaded / on the plan / free, red line = failed inspection) and a cost and margin panel (carrier cost, WIP, cost per place, freight sold, cost lost if places stay empty, expected margin, waiting to be invoiced).
* **Dashboard** has a "Needs attention" list: cut-offs, B/L held, failed inspections, unexpected arrivals, cars past free parking days, complaints past their deadline, driver licences and truck shaken/insurance expiring, lines waiting over 30 days. Plus a WIP tile for Accounts.
* **Accounting > Month-end > Month-end accruals:** finds finished inspections, repairs, vendor trips and drayage with no vendor bill yet and creates a draft entry Dr cost / Cr Accrued costs on the month end, plus its draft reversal on the 1st.
* **Accounting > Month-end > Recycle fee refunds:** track the recycle fee and its refund per car (to claim, claimed, received). How the refund is booked is still to confirm, so no entry is made.
* **Purchases > Not billed yet:** inspections and repairs not matched to a vendor bill yet.
* **Accounting > Month-end > Group loans:** movements and balances with the lenders (Tokyo Investments, Uni Tokyo, Chairman) once they are ticked as "Group-company lender".

### Screens (version 1.1)

* **Dashboard > Overview:** figure tiles (cars in yard, ready with no booking, failed inspections, free car places, cut-off soon, B/L held, trips today, amount to invoice, overdue invoices, open complaints), the car journey by stage, open containers by cut-off with a space bar, today's trips, revenue and cost per month, and cars by destination. Click any figure to open the list behind it. Each person only sees the tiles their role allows.
* **Boards (kanban)** for cars (by journey stage, with failed-inspection, repair, papers and days-in-yard badges), bookings (with a container space bar and cut-off countdown), trips (coloured by type, late trips flagged), cars in yard (by zone, with free days used), inspections and repair jobs.
* **Forms** have buttons at the top that open related records: a car opens its trips, yard stays, inspections, repairs, lines to invoice, invoices, complaints and profit; a booking opens its cars, drayage, lines to invoice, invoices, vendor bills, profit and WIP; a customer opens cars, bookings, lines to invoice and complaints. Coloured banners and corner ribbons warn about failed inspections, open repairs, missing papers, cut-off soon or passed, B/L held and full containers.
* **Lists** use coloured status badges, red/orange days, totals, and sensible default filters. Graph and pivot views are added for cars, bookings and lines to invoice.
* **Sample data:** Configuration > Accounts and defaults > **Load sample data** fills a test database with made-up customers, 22 cars, 6 bookings, trips, inspections, repairs, complaints and lines to invoice. **Remove sample data** deletes exactly those records. No accounting entry is posted. Never use it on live.

Screenshots are in [`docs/screenshots`](docs/screenshots).

### Container booking guide (six steps on one screen)

Every booking opens on a six-step guide: **1 Book**, **2 Carrier bill**, **3 Empty container to the yard**, **4 Load the cars**, **5 Back to port and sail**, **6 Invoice customers and release the B/L**. Each step says in plain words what to do, shows the one button to press (and the few boxes to type, such as the booking number, container and seal numbers and the B/L number), and turns green when done. A step left behind (for example the carrier bill while loading goes ahead) turns orange, "Still to do".

Each step has a **Money** line that says what was posted, with links to the entries:
* Carrier bill: the carrier's cost goes into WIP (shipment costs in progress), not cost yet.
* Close container: each loaded car takes its share from WIP into cost of sales (freight cost account).
* Sailed: whatever is left in WIP (empty places) goes to the unused space account.
* Invoices: revenue, cost and gross profit for the booking.

**Several containers and the B/L (1.5).** A booking can hold several containers. Each one has its own number, seal, size, places and cars. Press **Add a container** in step 4, and when you scan a car, pick the container it goes into. The cost (WIP) is shared over all places of the booking. The **B/L** (Shipping > Bills of lading) is now its own record and can cover any containers, including ones from different bookings with the same shipping line and destination. Make B/L, Issue B/L and Release B/L work for every container on it, and payment is checked across all of them. Existing bookings get one container line each, and existing B/L numbers become B/L records when the module is updated.

**Made easier after a full scenario run (1.5.1).** One button sets up the WIP accounts (step 2, or Configuration; sample data does it too). The carrier bill and the customer invoices can be confirmed right on the booking. Add cars asks whether a new customer pays per car or for the whole container. Scanning refuses a car that is not in the yard yet. RoRo bookings get a receipt list in step 4 and can have a B/L. A booking can only be closed when the carrier bill is confirmed and every line is invoiced and confirmed. The vendor bill window looks up to today by default.

**Fewer steps (1.5.2).** A whole booking now takes about 13 presses instead of about 24. Saving a booking with its carrier booking number confirms it. **Record carrier bill** makes and confirms the bill in one press, and sets up the WIP accounts the first time. Planning the drayage is no longer needed, because **Empty container arrived** does it. **Issue B/L** marks the export papers done and makes and issues the B/L for the booking's containers. **Sailed** records the container back at port. **Invoice customers** makes and confirms one invoice per customer. On a car, **Export papers ready** also makes it Ready for vanning. A truck trip finishes by itself when the last car is checked in at the gate, and **Delivered** finishes it in one press.

If the carrier bill is confirmed after the container was closed or sailed, its cost is released from WIP at once, so nothing stays behind. "Empty container arrived" and "Container back at port" are one-button steps that mark the drayage legs done.

### Not built yet (still to do or to confirm)

* Automatic posting of accruals on a schedule: the month-end accrual is a button that makes drafts, so Accounts checks before posting.
* Payroll deductions (P1.11) and the loan accounts themselves: chart-of-accounts and payroll setup, not app code. The lender statement screen is ready.
* Accounting for recycle fee refunds (tracked only until the treatment is confirmed).
* Moving data from the outside developers' current module. This app adds its own new records alongside it.
* Every point marked "(to confirm)" in the plan, such as parking, repair, customs and demurrage taxes, equal or size-based cost splits, and RoRo terminal charge accounts. These stay as settings.

## Tested

The app was installed on a fresh Odoo 19.0 Community database (source from December 2026) with no errors or warnings. It passes 69 automated tests (`ufi_shipping/tests`), which cover:
numbering (TRP-/PU-/DRY-/DRV-/BKG-/CMP-), a shared container with 5 cars from 2 customers (WIP release, unused space, invoices grouped by car, invoice-once, profit 103,000 - 70,000), whole-container rules, the 0-price block, the capacity limit, a failed-inspection car still loading, truck trip cost split and double-booking block, expired shaken, auction pickup, the make/model rule, parking charge after free days, unexpected and duplicate check-in, demurrage, RoRo, drivers seeing only their own trips, complaint SLA alerts, every screen opening, menus by role, the dashboard figures per role, the form buttons for every role, loading and removing sample data, the Add cars wizard, Invoice booking, month-end accruals, the install step that links accounts and taxes, and the six-step booking guide (including a carrier bill confirmed late), one B/L over several containers, a booking with several containers, and the 1.14 processes (vanning, trip board pairing, sealing closes the booking, inspection faults to repair, yard positions, the money page and the service fee setting).

The same tests run on GitHub after every change (Actions tab).

## How to install on the TEST database (never live first)

Custom apps like this one cannot be installed by uploading a file in Odoo Online. They must be placed on the server by whoever hosts the database. For ufishipping-dev1.odooafrica.com, that is the hosting company or the developers.

1. **Send the code to the host.** Give them this repository, or download it with the green **Code > Download ZIP** button on GitHub. Ask them to put the `ufi_shipping` folder in the server's custom addons folder for the **test database only** and restart Odoo. On Odoo.sh, they add it to the test (staging) branch.
2. **Turn on developer mode** in the test database: Settings > scroll to the bottom > **Activate the developer mode**.
3. **Update the apps list:** Apps > **Update Apps List** > Update.
4. **Install:** in Apps, remove the "Apps" filter, search **UFI Shipping**, and click **Activate**.
5. **Set the accounts:** Configuration > Accounts and defaults. Choose the WIP account ("Shipment costs in progress"), freight cost account (500001), unused-space account, accrued costs account and the journal for WIP entries. Then click Save. Create the WIP and Accrued Costs accounts first in Accounting > Chart of Accounts if they do not exist yet.
6. **Check the service products:** Sales > Services. Open each one and check the income account, expense account and taxes in the Accounting tab.
7. **Give people their roles:** Settings > Users > open a user > **UFI Shipping** section. The roles are Sales, Operations, Drivers, Yard, Accounts and Management (Read only or Administrator).
8. **Test** each request with the "Test" lines in the developer plan. Install on live only after the test database passes.

To update after a change: the host replaces the folder and restarts Odoo. Then go to Apps > UFI Shipping > **Upgrade**.

## For developers

```
odoo-bin -d test_db --addons-path=odoo/addons,/path/to/this/repo -i ufi_shipping --test-enable --test-tags /ufi_shipping --stop-after-init
```
