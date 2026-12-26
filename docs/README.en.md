# <img src="../web/src/assets/incake-mark.svg" width="38" alt=""> incake

**Track cash, securities and crypto in one ledger.**

incake is an open-source personal finance app that runs on your Mac. Reconcile each account in its own currency, see your net worth in one currency and separate spending from investment returns and exchange rate changes.

**Mac**　[DMG](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-macos-arm64.dmg)　[ZIP](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-macos-arm64.zip)　[Website and demo](https://incake.app/en)　[Installation](install.md#english)　[Quick start](#quick-start)　[Supported statements](#imports)　[中文](../README.md)

![July overview in the demo ledger showing book net worth, daily valuations and cash activity](screenshots/overview-en.png)

## Why did my net worth grow by more than I saved in cash?

In the demo ledger, July’s net cash inflow was **CNY 4,664.25**. Book net worth rose by **CNY 11,581.69**. Open **Reports** for July. Employment income, fair value gains and currency gains total CNY 19,194.42. Subtract CNY 7,612.73 in expenses and you get the change in net worth shown above.

For example, transferring $3,800 to your brokerage account reduces your bank balance but leaves net worth unchanged. Pay $1,200 up front for an annual subscription and spread it over 12 months. You’ll see a $1,200 payment and a $100 expense in the first month. incake tracks both with double-entry bookkeeping and accrual accounting.

<details>
<summary>See holdings and investment returns</summary>

![Demo BTC and QQQM holdings with costs in their original currencies and market values in CNY](screenshots/investments-en.png)

</details>

## Quick start

On the **Create a ledger** screen, choose **Try the demo ledger** and open **July 2026** to explore the figures above.

For your own ledger, choose CNY, HKD, USD or EUR as the functional currency. This choice is fixed when you confirm setup. Reconcile balances in their original currencies and view totals in the functional currency. You can leave the account list empty during setup.

1. **Import your first statement.** In **Accounts → Add account**, search for your bank and choose the matching region and account type. Click **Choose first statement** or drop the file into the window. Check the account name, month, currencies and transaction signs, then click **Add account and import**.
2. **Review and post.** Go to **Month-end close → Review and post**. Check transfers, refunds, possible duplicates and closing balances before posting. Close the month to issue the balance sheet, income statement, cash flow statement, statement of changes in equity and notes. In **Reports**, trace amounts to journal entries or export to Excel.
3. **Import the next statement.** In **Month-end close → Statements and sources**, select the month. Drop the file on the account row or click **Choose file**. incake uses the format saved for that account.

[First statements and currencies](statements.md#english)　[User guide](https://guide.incake.app/en)

<a id="imports"></a>

## Which statements can I import?

| Account or source | File or connection |
| --- | --- |
| HSBC Singapore, Chase, N26 Germany and others | [Find your bank among 177 community CSV layouts](https://github.com/leslieeeth/incake-connectors#directory). These layouts work offline |
| Bank of China | Debit card transaction PDF requested through mobile banking |
| HSBC Hong Kong | HSBC One monthly PDF |
| ZA Bank | Consolidated monthly PDF for a bank account or the separate investment account monthly PDF |
| N26 | Italian-language EUR monthly PDF for the main account |
| Alipay, WeChat Pay, AlipayHK | Alipay transaction CSV, WeChat Pay XLSX or AlipayHK Transaction Record Certificate PDF |
| Wise | English statement CSV or original multi-currency ZIP. Keep the filenames intact. You can also sync a connected account. Transaction history CSVs supply funding details |
| Interactive Brokers (IBKR), Kraken | Connect via IBKR Flex or Kraken to retrieve trades and holdings |

**Choosing a file.** If your bank offers several CSV exports, choose **View example** to compare the column order. Decrypt a password-protected PDF on your Mac before using it as your first statement.

**Checking currencies.** incake groups amounts by settlement currency. If your file omits the currency, select the account currency when prompted.

**No matching format?** Choose **Add another bank or institution** in the bank list. Once the account exists, go to **Cash activity → Add from CSV → Download template**. Fill in Date, Description and Amount for up to 100 transactions per file, covering one account, currency and month. [Request a format](https://github.com/leslieeeth/incake-connectors/issues/new?template=format.yml)

## Query your ledger with AI

[Download the optional MCP companion](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-mcp-macos-arm64.zip)　[Setup and access](interfaces/local-mcp.md#english)

The local MCP server defaults to read-only access to your main ledger. It stays on that ledger when you switch ledgers in the desktop app. A remote model may receive query results.

Your ledger and statements stay on your Mac. Connecting online accounts or checking for format updates contacts the relevant service. [Data and privacy](../SECURITY.md)

[Contribute a format](https://github.com/leslieeeth/incake-connectors#contribute)　[Report an issue](https://github.com/leslieeeth/incake/issues)　[Build from source](build.md)

[AGPL-3.0-only](../LICENSE)　[MIT connectors](../incake_connectors/LICENSE)　[Third-party notices](../THIRD_PARTY_NOTICES.txt)　[Branding](../BRANDING.md)
