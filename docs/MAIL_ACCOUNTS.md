# Gmail accounts and report threads

## Scope

The Shopee Gmail connection uses `sender_policy=account`. QC, RI, Check Gap,
handover-mail discovery and Sheet authorization are unchanged. Existing explicit
multi-sender monthly rotation remains compatible; it is not the account-switching
workflow.

## Storage and activation

- `mail_accounts.py` owns per-account files, keyed by SHA-256 of casefolded email.
- Gmail tokens and recipient profiles are separate files under the private data
  directory. Neither is a distributable application asset.
- `email-report.json` remains the active report configuration for existing callers.
- OAuth verifies identity before activation. A previous account's legacy token is
  preserved under its own key when necessary. New account mode never falls back to
  the shared legacy token file.
- Switching saves the previous account's recipient settings and restores those
  belonging to the newly selected account. A first-time account gets team defaults.
- Each file is replaced atomically. Activation writes the active configuration
  last. This is not a multi-file database transaction; failed setup can leave an
  inactive profile/token file while retaining the previous active configuration.

## Prepare and confirm

1. Prepare reads the source Sheet and inspects Gmail without sending mail or
   creating labels. A selected current-month thread does not require the WH label.
   Automatic discovery still uses the configured label (normally WH).
2. Resolve the current month's selected thread, then the account's last successful
   thread, then label discovery. Saved paths fetch fresh metadata directly instead
   of listing the label again. Multiple discovery matches stop preparation until
   the user explicitly selects a thread.
3. If no current-month thread exists, the previous month's thread supplies To/CC.
   Preview explicitly states that confirmation will create a new monthly thread.
   Missing both templates blocks sending.
4. The pending report stores sender and a preview of month, thread, subject, To/CC.
   The existing `xác nhận gửi mail` command is retained.
5. Confirmation rejects a changed active sender. It rechecks Gmail identity and
   resolves recipients again. A changed preview returns `email_preview_changed`,
   retains the Excel attachment, and requires another explicit confirmation.
   The original pending expiry and confirmation actor remain unchanged.
6. Thread reservations are scoped to sender + month. The old global month owner
   does not block another account. Unknown legacy thread ownership is not assigned
   to a newly selected account.
7. Existing uncertain-delivery protection remains. No automatic resend after an
   ambiguous Gmail send. Delivery attempts are retained in `email_delivery_history`
   per sender, including when generated attachment filenames are reused.

## Thread selection

Settings → Email → Luồng báo cáo Gmail offers a month selector and read-only
discovery. Text equivalents are `tìm luồng mail 09/12/2026` and
`chọn luồng mail <choice>`. Discovery checks the authenticated sender and verifies
the exact month from each thread's subject. Offers expire after 15 minutes and are
bound to the requesting owner and current sender. A new search invalidates the
same owner's old offers. Selection alone never sends mail.

Discovery uses Gmail subject search, at most five listing pages and 100 distinct
thread metadata reads; over-limit searches stop without saving partial choices.
The selector shows at most 50 matching threads. Subject and recipients are rendered
as text. It does not inspect message bodies or attachments. Threads without a
recognizable month in the subject still require the existing report naming format.

## Compatibility

Old single-sender configurations can send using their existing setup without a
global month lock. Reconnect Gmail in Settings to enable the full account-profile
and preview workflow. Older pending reports without previews must be prepared again
after enabling account mode. Reconnecting Gmail does not grant Google Sheet access.

## Verification

Offline regressions cover A→B→A settings, account token isolation, old pending
reports, another account's existing monthly thread, ambiguous threads, changed
To/CC, new-month preview, legacy threads, failed OAuth, retained delivery history
and uncertain sends. Real mailbox acceptance requires a separate user-triggered
send; automated tests do not send email.
