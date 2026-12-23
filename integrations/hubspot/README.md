# HubSpot card

Shows on a company in HubSpot: whether it can be contacted, the next available date, its fatigue, and the recommended action with its reason.

**Not yet tried in a HubSpot account.** The project files follow HubSpot's documentation for platform version 2025.2, and the component compiles against `@hubspot/ui-extensions` 1.3.0.

## Set up

1. Replace `https://api.harmoni.io` in `src/app/app-hsmeta.json` and `src/app/cards/AccountCard.jsx`, and the redirect address in `app-hsmeta.json`, with your own addresses.
2. Set `HUBSPOT_CARD_URL` for the API to the card's address, exactly as in `AccountCard.jsx`. The signature covers this address.
3. With the [HubSpot CLI](https://developers.hubspot.com/docs/developer-tooling/local-development/hubspot-cli/install-the-cli), in this folder:

   ```bash
   hs project install-deps
   hs project upload
   ```

4. Use the client ID and secret of this app as `HUBSPOT_CLIENT_ID` and `HUBSPOT_CLIENT_SECRET`. The card works only for accounts that connected this app to harmoni.
5. In HubSpot, add the card to the company page.

## Check in a test account

- The card's requests must carry `X-HubSpot-Signature-v3`. HubSpot's pages disagree about the version for cards. If they carry only version 2, the API answers 401 and the card shows "harmoni could not be reached".
- A company that harmoni does not know shows "harmoni has no activity for this company".
