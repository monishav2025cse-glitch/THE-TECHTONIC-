# ReverseMarket

A beginner-friendly reverse marketplace demo. Buyers post a requirement, providers submit offers, and ReverseMarket ranks each offer using **Budget Compatibility (40%)**, **Delivery Compatibility (30%)**, and **Requirement Relevance (30%)**. Buyers can compare proposals, shortlist providers, and select an offer. All budget and offer prices are in Indian Rupees (INR).

## Run locally

1. Open this folder in a terminal.
2. Create and activate a virtual environment:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

   On Windows PowerShell, activate with `.\.venv\Scripts\Activate.ps1`.

3. Install the only dependency and launch the app:

   ```bash
   pip install -r requirements.txt
   python app.py
   ```

4. Visit [http://127.0.0.1:5000](http://127.0.0.1:5000). SQLite is initialized automatically and seeded with the College Event Website scenario and four provider offers.

## Demo sign-ins

- Buyer: `buyer@reversemarket.demo` / `buyer1234`
- Provider: `provider@reversemarket.demo` / `provider1234`

These local demo accounts are seeded automatically. You can also create a buyer or provider account from the sign-in page; passwords are hashed in SQLite. This remains a hackathon prototype, so set a strong `SECRET_KEY` and add production security protections before deployment.

## Scoring notes

- **Budget (40%)**: Offers within the buyer's budget range, or below its minimum, score 100. Offers over the maximum lose points in proportion to how far they exceed it.
- **Delivery (30%)**: An offer that fits before the deadline scores 100. A late offer is reduced in proportion to the available time versus its delivery time.
- **Relevance (30%)**: Requested feature coverage carries 60% of this component, local TF-IDF brief/offer text similarity 25%, and category overlap 15%.

The dashboard recommends the highest weighted match and explains its budget, deadline, and feature fit. Each component is shown beside the total so the ranking is easy to explain during a demo. This is a lightweight local content-based recommender; it does not send buyer or provider data to an external AI service. The seeded College Event Website budget is ₹60,000–₹1,00,000. The database file is created as `reversemarket.db` in this folder. Existing demo amounts are automatically migrated to INR. Remove it to reset the seeded demo data.

## API routes

- `GET /api/dashboard?requirement_id=<id>`: requirements, the selected buyer brief, ranked offers, and scoring weights.
- `POST /api/requirements`: create a buyer brief.
- `POST /api/requirements/<id>/preview`: preview a provider's draft match without saving an offer.
- `POST /api/requirements/<id>/offers`: submit a provider offer.
- `POST /api/offers/<id>/shortlist`: toggle an offer's shortlist state.
- `POST /api/offers/<id>/select`: select an offer for its requirement.

The POST routes accept JSON. See `static/js/app.js` for the field names used by the browser forms.

## Verify

Run the focused API tests with:

```bash
python -m unittest
```