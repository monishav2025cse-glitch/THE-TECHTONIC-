import os
import sqlite3
import tempfile
import unittest

from app import create_app, format_inr


class MarketplaceApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "DATABASE": os.path.join(self.temp_dir.name, "test.db"),
        })
        self.client = self.app.test_client()

    def login(self, role):
        return self.client.post("/login", data={
            "email": f"{role}@reversemarket.demo",
            "password": f"{role}1234",
            "role": role,
        })

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_demo_is_seeded_and_offers_are_ranked(self):
        self.login("buyer")
        response = self.client.get("/api/dashboard")
        payload = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["requirement"]["title"], "College Event Website")
        self.assertEqual(payload["requirement"]["budget_min"], 60000)
        self.assertEqual(payload["requirement"]["budget_max"], 100000)
        self.assertEqual(payload["offers"][0]["price"], 82000)
        self.assertEqual(len(payload["offers"]), 4)
        self.assertEqual(payload["offers"], sorted(payload["offers"], key=lambda offer: -offer["score"]))
        recommendation = payload["recommendation"]
        self.assertEqual(recommendation["offer_id"], payload["offers"][0]["id"])
        self.assertEqual(recommendation["score"], payload["offers"][0]["score"])
        self.assertEqual(len(recommendation["reasons"]), 3)
        self.assertIn("TF-IDF", recommendation["method"])
        self.assertGreaterEqual(payload["offers"][0]["text_similarity_score"], 0)
        self.assertEqual(payload["weights"], {"budget": 0.4, "delivery": 0.3, "relevance": 0.3})

    def test_buyer_can_post_brief_and_provider_can_submit_offer(self):
        self.login("buyer")
        requirement_response = self.client.post("/api/requirements", json={
            "category": "Design",
            "description": "Create a new brand identity",
            "budget_min": 20000,
            "budget_max": 50000,
            "deadline": "2026-12-01",
            "location": "Remote",
            "skills_features": ["Brand strategy", "Logo design"],
        })
        self.assertEqual(requirement_response.status_code, 201)
        requirement_id = requirement_response.get_json()["requirement"]["id"]
        empty_dashboard = self.client.get(f"/api/dashboard?requirement_id={requirement_id}").get_json()
        self.assertIsNone(empty_dashboard["recommendation"])
        self.login("provider")
        offer_data = {
            "provider_name": "Studio Demo",
            "price": 35000,
            "delivery_days": 12,
            "proposal": "Brand strategy and logo design package.",
            "experience": "Five years in visual identity.",
            "skills_services": ["Brand strategy", "Logo design"],
        }
        preview = self.client.post(f"/api/requirements/{requirement_id}/preview", json=offer_data)
        offer_response = self.client.post(f"/api/requirements/{requirement_id}/offers", json=offer_data)
        self.assertEqual(offer_response.status_code, 201)
        self.assertEqual(offer_response.get_json()["offer"]["score"], preview.get_json()["score"])
        self.assertGreater(offer_response.get_json()["offer"]["score"], 0)

    def test_provider_can_preview_a_match_without_saving(self):
        self.login("provider")
        preview = self.client.post("/api/requirements/1/preview", json={
            "provider_name": "Preview Studio",
            "price": 80000,
            "delivery_days": 12,
            "proposal": "Responsive event registration with an editable schedule.",
            "experience": "Five years of event website work.",
            "skills_services": ["Responsive design", "Event registration", "Schedule and lineup"],
        })
        self.assertEqual(preview.status_code, 200)
        self.assertGreater(preview.get_json()["score"], 0)
        self.client.post("/logout")
        self.login("buyer")
        self.assertEqual(len(self.client.get("/api/dashboard").get_json()["offers"]), 4)

    def test_buyer_can_shortlist_and_select(self):
        self.login("buyer")
        offer_id = self.client.get("/api/dashboard").get_json()["offers"][0]["id"]
        shortlist = self.client.post(f"/api/offers/{offer_id}/shortlist")
        selected = self.client.post(f"/api/offers/{offer_id}/select")
        self.assertTrue(shortlist.get_json()["shortlisted"])
        self.assertTrue(selected.get_json()["selected"])

    def test_demo_accounts_open_their_role_workspaces(self):
        buyer_response = self.login("buyer")
        self.assertEqual(buyer_response.location, "/dashboard")
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        self.client.post("/logout")
        provider_response = self.login("provider")
        self.assertEqual(provider_response.location, "/provider")
        provider_page = self.client.get("/provider")
        self.assertEqual(provider_page.status_code, 200)
        self.assertIn("₹60,000–₹1,00,000", provider_page.get_data(as_text=True))

    def test_selected_offer_closes_requirement_for_providers(self):
        self.login("buyer")
        offer_id = self.client.get("/api/dashboard").get_json()["offers"][0]["id"]
        self.client.post(f"/api/offers/{offer_id}/select")
        self.client.post("/logout")
        self.login("provider")
        provider_page = self.client.get("/provider").get_data(as_text=True)
        self.assertIn("Nothing to bid on just yet", provider_page)
        self.assertNotIn("College Event Website", provider_page)

    def test_buyer_can_delete_owned_requirement_and_its_offers(self):
        self.login("buyer")
        response = self.client.post("/api/requirements", json={
            "title": "Temporary brief",
            "category": "Design",
            "description": "Create a simple brand identity.",
            "budget_min": 20000,
            "budget_max": 50000,
            "deadline": "2026-12-01",
            "location": "Remote",
            "skills_features": ["Brand strategy"],
        })
        requirement_id = response.get_json()["requirement"]["id"]
        self.client.post("/logout")
        self.login("provider")
        offer_response = self.client.post(f"/api/requirements/{requirement_id}/offers", json={
            "provider_name": "Studio Demo",
            "price": 30000,
            "delivery_days": 10,
            "proposal": "Brand strategy and identity design.",
            "experience": "Five years of design work.",
            "skills_services": ["Brand strategy"],
        })
        self.assertEqual(offer_response.status_code, 201)
        self.client.post("/logout")
        self.login("buyer")
        deleted = self.client.delete(f"/api/requirements/{requirement_id}")
        self.assertEqual(deleted.status_code, 200)
        with sqlite3.connect(self.app.config["DATABASE"]) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM offers WHERE requirement_id = ?", (requirement_id,)
            ).fetchone()[0], 0)

    def test_buyer_cannot_delete_another_buyers_or_demo_requirement(self):
        self.client.post("/signup", data={
            "name": "Another Buyer",
            "email": "another@example.com",
            "password": "strong-pass-123",
            "role": "buyer",
        })
        own_id = self.client.post("/api/requirements", json={
            "category": "Design",
            "description": "New logo design.",
            "budget_min": 10000,
            "budget_max": 20000,
            "deadline": "2026-12-01",
            "location": "Remote",
            "skills_features": ["Logo design"],
        }).get_json()["requirement"]["id"]
        self.client.post("/logout")
        self.login("buyer")
        demo_id = self.client.get("/api/dashboard").get_json()["requirements"][-1]["id"]
        self.assertEqual(self.client.delete(f"/api/requirements/{own_id}").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/requirements/{demo_id}").status_code, 409)

    def test_rupee_amounts_use_indian_grouping(self):
        self.assertEqual(format_inr(100000), "₹1,00,000")

    def test_login_rejects_wrong_password_and_role(self):
        response = self.client.post("/login", data={
            "email": "buyer@reversemarket.demo",
            "password": "wrong-password",
            "role": "buyer",
        })
        self.assertEqual(response.status_code, 401)
        wrong_role = self.client.post("/login", data={
            "email": "buyer@reversemarket.demo",
            "password": "buyer1234",
            "role": "provider",
        })
        self.assertEqual(wrong_role.status_code, 401)
        self.assertEqual(self.client.get("/api/dashboard").status_code, 401)
        self.assertEqual(self.client.post("/api/requirements/1/preview", json={}).status_code, 401)
        self.assertEqual(self.client.delete("/api/requirements/1").status_code, 401)

    def test_signup_creates_buyer_and_provider_accounts(self):
        buyer_response = self.client.post("/signup", data={
            "name": "New Buyer",
            "email": "buyer@example.com",
            "password": "buyer-pass-123",
            "role": "buyer",
        })
        self.assertEqual(buyer_response.location, "/dashboard")
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        self.client.post("/logout")
        provider_response = self.client.post("/signup", data={
            "name": "New Provider",
            "email": "provider@example.com",
            "password": "provider-pass-123",
            "role": "provider",
        })
        self.assertEqual(provider_response.location, "/provider")
        self.assertEqual(self.client.get("/provider").status_code, 200)

    def test_signup_rejects_weak_password_and_duplicate_email(self):
        weak_password = self.client.post("/signup", data={
            "name": "New Buyer",
            "email": "new@example.com",
            "password": "short",
            "role": "buyer",
        })
        self.assertEqual(weak_password.status_code, 400)
        account = {
            "name": "New Buyer",
            "email": "new@example.com",
            "password": "strong-pass-123",
            "role": "buyer",
        }
        self.assertEqual(self.client.post("/signup", data=account).status_code, 302)
        self.client.post("/logout")
        self.assertEqual(self.client.post("/signup", data=account).status_code, 409)


if __name__ == "__main__":
    unittest.main()