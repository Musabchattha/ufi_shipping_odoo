# UFI Accounts dashboard

A small web page that runs in its own Docker container on the office server. You upload bills,
receipts and bank statements. The AI (OpenAI) reads them, the dashboard checks every number, and
then it sends them to the main Odoo (ufishipping.carbizerp.com): bills as drafts, then posted when you
press **Post**, and bank lines matched to their invoices and bills.

It never touches Odoo's code or database directly. It only uses Odoo's official API with an API key,
so it works the same on the test copy and on the live Odoo.

## It learns from the entries already in Odoo

- **Bills and invoices:** once the contact is known, the dashboard reads that contact's latest posted lines in Odoo
  and books the new lines the same way (account and tax), and copies the analytic distribution the contact nearly
  always uses on that account. Each line shows a ↺ note saying why. If following the past would break the printed
  total, the document's own tax is kept and you get a warning.
- **Cash receipts without a contact:** each line is compared with earlier receipt lines in Odoo and booked like the
  closest one.
- **Bank and cash lines:** lines already matched in Odoo teach it which contact a bank text belongs to, and which account
  lines like “ｺｳｿｸﾋ ETC” or “ﾃｽｳﾘﾖｳ” were booked to. The matching page proposes the same account for new ones.
- What you correct in the dashboard is remembered too.

## Musashino Bank statements (武蔵野銀行 入出金明細 PDF)
- The PDF is read straight from its text, not by the AI, so every date and amount is exact. The running balance is
  checked on every line; if anything does not add up, the AI reader is used instead and tells you why.
- Every line gets an English description: 手数料 = Bank transfer fee, 支払機 = ATM cash withdrawal, ＰＢ = transfer
  to a person or company (name romanised), money in = Received from (name). Names are translated once by the AI
  and remembered. If you correct the English on the statement page, your wording is used next time.
- What Odoo gets as the label is set in Settings: English | Japanese (default, best for matching), English only,
  or Japanese only.
- ATM withdrawals with 手数料２２０: the ¥220 goes to Bank fees and the rest is the transfer to the cash book.

## Japanese bills in English
- Each bill line gets an English description next to the Japanese as printed (car names, chassis and container
  numbers are kept as they are). Edit the English on the bill page; your wording is remembered for that text.
- A vendor that is not in Odoo yet can be created from the bill page with its English name (the printed Japanese
  name goes into the contact's notes, and the dashboard remembers which contact that printed name means).
- Settings → Bill line text in Odoo: English | Japanese (default), English only, or Japanese only.
- The original PDF is attached to the bill in Odoo, named date_contact_number.pdf.

## Vendor bills and purchase receipts
- Vendor bills (請求書 from a company) are entered with the vendor. Purchase receipts (shop, petrol, parking, toll,
  restaurant receipts, already paid) are entered with no vendor; the shop name goes in front of the receipt number
  in Odoo's reference. Wrongly sorted ones: tick them on Bills & invoices and press "Make ticked purchase receipts"
  or "Make ticked vendor bills"; their Odoo drafts are changed in place, nothing is deleted.
- Paying: the payment is created first (Odoo's Register Payment) in the bank or cash journal, then matched with the
  statement or cash book line. When a receipt is posted and exactly one bank/cash line fits (same amount within
  7 days, and the shop named or no other line with that amount), this happens by itself and says whether it was
  bank or cash. Otherwise pick the line, or choose "Paid from Cash/Bank" to create the payment now; it is offered
  on the Match page when the statement or cash book line arrives.

## Customer receipts and part payments
- Money received is matched to the customer's open invoices by name and amount: one invoice, two to four invoices
  that add up, or the oldest invoices first. When the money is less than what is open, the oldest invoices are paid
  in full and the next one in part (it stays open in Odoo for the rest). The same works for paying vendor bills.

## Duplicate guard
- Red (blocks): the same contact and bill number, or the same contact, date and total, is already in Odoo or uploaded.
- Yellow (must be ticked): the same number from another vendor, or the same contact and amount within 60 days.
- A possible duplicate found after you ticked the warnings stops posting until you tick again.

## Missing bills
- The Missing bills page lists money paid out of bank or cash with no bill in Odoo: not matched yet, booked straight
  to a cost account with nothing attached, or paid to a vendor on account. Bank fees and internal transfers are left
  out (and any accounts you list in Settings). Download the Excel list for Japan and mark payments as asked.

## Email inbox
- Settings → Email inbox: IMAP server, address and app password (stored encrypted). Every PDF or photo attached to new
  mail is read like an upload, within a few minutes. Mail is never deleted or moved. "statement", "cash" or "ledger"
  in the subject sends the file to that reader instead. Optionally accept mail only from listed senders.

## What it checks before anything goes to Odoo

**Bills, receipts and invoices**
- The lines add up to the total printed on the document (using Odoo's own yen rounding).
- After the draft is created, Odoo's own total must equal the printed total, or posting is blocked.
- The contact exists in Odoo. If not, you pick it (or create it in Odoo first).
- The bill is not already in Odoo (same contact and number, or same contact, date and total) and was not uploaded twice.
- Every line has an account, and the tax fits (purchase tax on bills, sales tax on invoices).
- The account matches what earlier bills from the same vendor used. If not, a yellow warning asks you to look.
- The date is not in the future.
- Tax-inclusive prices (for example EAA) are turned into prices before tax.

Red items block the entry. Yellow items need you to tick “I have checked the warnings”.

**Bank statements and cash books**
- Opening balance + all lines = closing balance, so no line is missing.
- The running balance agrees on every line, so no line is misread.
- Odoo's bank balance before the statement equals the statement's opening balance.
- Lines already in Odoo are skipped, so uploading the same month twice does no harm.

**Bank matching**
- Each unmatched bank line in Odoo gets the invoice or bill it most likely pays: by invoice number in the bank
  text, by contact name (katakana names are recognised), by exact amount, or by two to four invoices that add up.
- If a customer paid a little less (the bank transfer fee), the difference goes to 620000 Bank Fees.
  The largest difference allowed is set in Settings (default ¥1,000).
- Bank fees, interest and transfers with no invoice can be booked straight to an account.
- Internal transfers (ATM cash from the bank into the cash book, bank to bank): when the same amount leaves one
  bank/cash journal and arrives in another within 3 days, the two lines are shown as a pair. Both go to the
  Liquidity Transfer account (Odoo's own, or the one set in Settings) and are matched to each other, so the money
  is not counted as income or expense and not counted twice. If only one side is in Odoo yet, book it to the
  transfer account; when the other side arrives it is matched to it.
- Everything is checked again in Odoo just before the match is saved.
- The dashboard remembers which contact a bank name belongs to and which account you used for a bank text.

**Manual ledgers (Ledger check)**
- Upload the Japan team's customer or supplier ledgers (Excel, CSV or PDF; one file may hold several).
- First it checks the ledger itself: opening + charges − payments = closing, and the running balance on every line
  (this is how errors such as a ¥721,000 that should be ¥721,700 show up).
- Then it compares it with the contact's receivable (customer) or payable (supplier) lines in Odoo: the balance at the
  end of the period, and every line, in four groups: matched, in the ledger but not in Odoo, in Odoo but not in the
  ledger, and same document with a different amount (including payments short by a bank fee).
- It says whether the lines fully explain the balance difference, and gives an Excel file of the result.

Files are tidied into `data/files/<year-month>/<type>/<date>_<contact>_<number>.pdf`, and each PDF is attached to its
bill in Odoo. Every action is written to the **Activity log**.

## Setting it up on the server (one time)

You need Docker on the server (it is already there for the test Odoo).

1. Copy the `ufi_accounting_dashboard` folder to the server, for example to `~/ufi-accounts`.
2. In that folder run:
   ```
   ./install.sh
   ```
   It creates a password, prints it once, and starts the dashboard. Write the password down.
3. Open `http://10.90.20.35:8090` in the browser and sign in with name `musab` and that password.
   (To change the name or password later: edit the `.env` file in the folder, then run `docker compose up -d`.)

## Making the Odoo API key (in the main Odoo)

Use a separate Odoo user, so you can see in Odoo what the dashboard did and switch it off at any time.

1. In Odoo go to **Settings → Users & Companies → Users → New**. Name: `Accounts Bot`. Email/login: any address you control.
2. Under **Access Rights**, set **Accounting** to **Accountant** (on the test copy without the Accounting app:
   **Invoicing: Billing Administrator**, and tick **Show Full Accounting Features** in Technical settings).
3. Save. Then click **Action → Change Password** or sign in as that user once.
4. Signed in as **Accounts Bot**, open **My Profile (top-right) → Account Security → New API Key**. Name it `dashboard`,
   pick the longest duration offered, and copy the key. Odoo shows it only once.
5. In the dashboard, open **Settings**, fill in:
   - Odoo address: `https://ufishipping.carbizerp.com`
   - Database name: leave empty unless Odoo asks you to choose a database when you sign in.
   - Odoo API key: paste it.
   - OpenAI API key: paste yours.
6. Press **Save**, then **Test connections**. You should see “Odoo OK … currency JPY” and “OpenAI OK”.

Odoo API keys expire. When the test says the key is refused, make a new key (step 4) and paste it in Settings.
The keys are stored encrypted on the server and are never shown again in the dashboard.

## Daily use

1. **Upload** page: drop bills (PDF or photos) in the left box. In the middle box choose **Bank statement** or **Cash book**, then drop the file (PDF, CSV, Excel or photo). Cash books go to the Odoo Cash journal and are checked and matched the same way.
2. **Bills & invoices → Needs your check**: open each one. The PDF is on the left, the entry on the right.
   Fix anything red, tick the warnings box if there are yellow items, then press **Post in Odoo**.
   You can also tick several on the list and press **Post in Odoo** once.
   After posting, a **Payment** box lists the unmatched bank or cash lines in Odoo that look like its payment
   (same amount, same contact). Press **Pay with this line**: the bill is matched to the bank line and shows as
   paid in Odoo. So you can load the statement first and the bills afterwards, or the other way round.
3. **Bank statements**: open the new statement. If all checks are green, press **Send to Odoo**.
4. **Ledger check**: upload a manual ledger, check the Odoo contact is right, and read the four groups.
   Press **Download Excel** to send the differences to the Japan team.
5. **Match bank lines**: green suggestions are already ticked. Look at the yellow and red ones, tick the right ones,
   and press **Match ticked lines in Odoo**. Lines with no match are usually missing invoices: add them in Odoo and refresh.

If the AI gets something wrong again and again (for example the account for one vendor), add one plain sentence to
**Settings → Accounting rules**, such as “Bills from Oyama Remicon go to 151002 Construction In Progress”.

## Safety

- Sign-in with a password, locked for 15 minutes after 8 wrong tries.
- Keep it on the office network. Do not open port 8090 to the internet. If it must be reached from outside,
  put it behind https and set `COOKIE_SECURE=1` in `.env`.
- **Auto-post is off** by default. Nothing is posted without your click. You can turn on “post by itself when there
  are no red or yellow items” in Settings later, once you trust it.
- Back up the `data` folder (it holds the uploaded files and the dashboard's records).

## For a developer

Python 3.13, FastAPI, SQLite, no other services. Odoo is reached with the JSON-2 API (`/json/2/<model>/<method>`,
bearer API key). OpenAI is reached with the Responses API with strict JSON schemas (`app/ai.py`); the model is set in
Settings. Bank matching replaces the statement line's suspense line with receivable/payable lines and reconciles
them (`app/bank.py: reconcile`), which is what Odoo's own reconcile screen does.

## Contact names in English
Contacts with Japanese names in Odoo are shown in English everywhere in the dashboard, with the Japanese in small text beside it (drop-downs show "English (Japanese)"). English names come from the AI once and are remembered; correct them on the **Contact names** page. That page can also rename ticked contacts in Odoo itself: Odoo gets the English name, the Japanese name is added to the contact's notes, and "Put Japanese name back" undoes it. Nothing changes in Odoo until you press Rename.

## Vendors not in Odoo
Vendor bills whose vendor is not in Odoo yet are highlighted in orange on the Bills list, with a note at the top and "Show only these". Check the English name on the row and press **Add to Odoo** (or tick several and press **Add ticked vendors to Odoo**). Bills printed with the same name get the same new vendor. Shop receipts don't need a vendor.

## Several receipts paid by one cash line (highway tolls)
The Match page also looks for purchase receipts that together make up one cash or bank payment exactly, e.g. a ¥6,210 toll advance = ¥1,130 + ¥5,080 tickets. Tickets carrying the line's container number go first (also when OCR split the number); the rest is filled from tickets of the same driver dated 1 day before to 3 days after the line. A ticket for another container is never used. Tickets are shared out over all lines together, container lines first, then closest dates. Only groups made wholly of container tickets are ticked for you; the rest are marked "check", with any other sets that fit listed. Ticking it makes a payment for each receipt from that line and matches them all together.
Before "Record payment" or the automatic receipt payment, the dashboard checks that no cash/bank line around that date is already booked straight to a cost account for the same cost; if one is, it stops and shows it, so the cost is not counted twice.

### Toll trips with a missing ticket, and OCR slips
When the tickets carrying a line's container add up to less than the line (often one leg has no paper ticket: ETC or lost), the Match page offers to pay those tickets and book the rest to the tickets' own cost account, labelled "No ticket for ¥X" (at most half of the line; always "check"). A container read one character off by OCR (TILU/TLLU) is accepted when the driver and day fit and no line has that exact container.

## Fix bookings
Bank and cash lines are never booked straight to Outstanding Payments/Receipts, receivable/payable, bank/cash, suspense, or the transfer account (that one only for lines that say ATM/transfer). What was learned from older lines matched with payments now follows the payment to the bill it paid and uses that bill's cost account. "Bank fees" is only guessed for real bank/ATM charges. Wrong remembered accounts are cleaned at start. The **Fix bookings** page lists lines already booked to a payment account with no payment behind them, or to bank fees for something that is no bank fee, with a suggested account; ticked lines are reset to draft, moved to the chosen account and posted again, only when you press Fix.

## How sure the Match page is
- Trip lines (container number, toll, highway, diesel, fuel, gasoline, AdBlue/urea, 軽油, ガソリン, 燃料, アドブルー, 高速, ETC): a driver's name is never taken as a customer or vendor; only receipts (by container/driver) or an invoice number in the text count.
- An amount that fits only by chance (no contact, no reference) is offered only within 60 days and marked **weak**. Anything months older than the line is marked weak too.
- Several invoices of the contact that add up exactly are tried before a part payment. Part payments need a sure contact and invoices from the last 6 months, and are labelled PART PAYMENT and "check".
- Internal transfers need ATM/withdrawal/transfer wording, or the name of one of your banks, on both sides; "Transfer to NAME" is a payment, not a transfer.

## Japan's ledgers on the Match page
When customer or vendor ledgers from Japan are uploaded on Ledger check (and tied to an Odoo contact), every payment written in them is used as evidence: a bank/cash line with the same amount within 5 days gets "📒 ledger" and "Supported by Japan's ledger". If the ledger line names invoice numbers, those invoices are picked (exact, or a part payment oldest first); a weak amount-only guess on another line gives way. A line with no match gets one from that contact's open items. Only when exactly one ledger contact fits.

The Match page also loads faster: open items, receipts and the transfer account are kept for 90 seconds (dropped at once after any change in Odoo), and texts the AI found no contact for are not asked again.

## Payments and matching: two steps, each asked
Nothing is paid or matched by itself (automatic receipt payment is off). On the Match page a line that pays invoices, bills or receipts shows "step 1: needs a payment": tick it and press **1. Create payments for ticked** (asked) — the payments are made in that line's bank/cash journal on its date, nothing is matched. The line then shows "step 2: payment made": tick it and press **2. Match ticked lines** (asked). A payment already in Odoo with the same amount (not matched to any line) is offered first, so no second payment is made. On a bill page the same: "Pay from this line" creates the payment (asked), then "Match with this line" matches it (asked). "Refresh" on the Match page reads Odoo again at once.

## Receipts with the spender's name
One PDF with several receipts is split into one entry per receipt. The name of the UFI person who spent the money (written or handwritten on the receipt) is read as "Spent by" (editable on the receipt page) and goes into the Odoo reference ("FamilyMart 4411 · spent by Nasir"). On the Match page, cash/bank lines naming that person are matched with their receipts: one receipt or several that add up exactly, dated up to a week before or after the line (reimbursed later or advanced). Still the two asked steps: create payments, then match.

## Search and read again (Bills & invoices)
The search bar on **Bills & invoices** finds documents by any word or amount (shop or vendor, number, line text, total, date, Odoo name). Narrow it with **Spent by** (the person written on the receipt), type, status and dates; the total of what is shown is at the bottom.

**Read ticked again** has the AI read the ticked documents once more, for example to pick up spent-by names on older receipts. Nothing changes until you open **Read again** and tick the readings that are right:
- not in Odoo yet or a draft: updated;
- posted and not paid: reset to draft, updated and posted again;
- paid: only the shop, number and spent-by in the reference can change; anything else is refused and must be done in Odoo.
A name, number or date the AI misses on the second reading is kept as it was, not wiped.
