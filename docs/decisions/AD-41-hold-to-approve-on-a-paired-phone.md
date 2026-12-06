# AD-41: Hold to approve on a paired phone

- **Status:** adopted by Rodrigo on 6 December 2026 ("apply all", idea 15 of the short-features
  brainstorm), built in slice SF-d.
- **Amends:** AD-39 item 4 for the phone's approval card only. The server is unchanged.
- **Unchanged:** the exact one-use approval (action ID + payload hash + one-use code, AD-30 12.2);
  the code is still issued by `POST /api/v1/approvals/{id}/code` and spent by
  `POST /api/v1/approvals/{id}`; every write from the phone is still signed by the device (AD-39);
  the desktop keeps typing the code; held commands and confirmations that need the app code
  (AD-38 rule 9, `held_commands.behaviour`) keep typing it everywhere.

## Decision

On a paired phone (a device key is held, AD-39), the approval card replaces the six code boxes with
one **press-and-hold** control ("Hold to approve change ab12cd"): holding it for 1.5 seconds asks the
server for the code and sends it back with the approval, two signed requests, in one deliberate
gesture. Releasing early does nothing. The keyboard and screen-reader path is a button that needs a
second press within five seconds ("Press again to approve change ab12cd"), so no one needs a long
press. Deny stays one tap.

## Why this does not weaken the approval

- The typed code never protected against a script in the page: the page asks the server for the
  code and shows it, so anything that can run in the page can read it and type it. Its job was to
  make the owner do something deliberate. On the phone, the hold (or the second press) does that.
- The phone adds a possession factor the desktop does not have: both requests carry the device's
  signature, made with a key that never crossed the network, so the approval is provably from the
  paired phone. A third party writing "approved" is still only source text.
- AD-38's concern ("an app holding the CLI context could reissue and approve in one request") is
  about a context minting its own approval. Here the code is still minted by the server for that
  action and payload hash, spent once, and the two requests stay separate and signed.

## Known limits

- An attacker who can change the app served over plain HTTP (AD-39 known limit) could approve
  without the hold, exactly as they could before by reading the code; the remedy is still TLS
  pinned at pairing.
- A pocket press cannot approve: the card must be open and in view, and the hold is 1.5 seconds on
  a control that sits under the change text.
- The phone's own copy of what it approved (SF-d, "Approved from this phone") compares a hash kept
  in the phone's storage with the hash the server reports over the same plain-HTTP channel. It
  shows a drift between what the phone approved and what the server later records; it is not
  tamper evidence against someone who can rewrite the home network's traffic, so the badge says
  "approved from this phone", never "verified".
