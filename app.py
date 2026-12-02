import json
import os
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from math import log, sqrt
from pathlib import Path

from flask import Flask, current_app, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
WEIGHTS = {"budget": 0.40, "delivery": 0.30, "relevance": 0.30}
STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "into", "is", "it", "of", "on", "or", "our", "the", "their",
    "this", "to", "with", "will", "your", "website", "site", "build",
}


def create_app(test_config=None):
    app = Flask(__name__)
    is_production = os.environ.get("REVERSEMARKET_ENV", "development") == "production"
    secret_key = os.environ.get("SECRET_KEY")
    if not secret_key:
        if is_production:
            raise RuntimeError("SECRET_KEY must be set when REVERSEMARKET_ENV=production.")
        secret_key = "reversemarket-local-demo-key"
    app.config.from_mapping(
        DATABASE=os.environ.get("REVERSEMARKET_DB", str(BASE_DIR / "reversemarket.db")),
        SECRET_KEY=secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_production,
    )
    if test_config:
        app.config.update(test_config)
    app.jinja_env.filters["inr"] = format_inr

    with app.app_context():
        initialize_database()

    @app.teardown_appcontext
    def close_database(exception=None):
        connection = g.pop("database", None)
        if connection is not None:
            connection.close()

    @app.get("/healthz")
    def healthz():
        get_db().execute("SELECT 1")
        return jsonify({"status": "ok"})

    @app.get("/")
    def index():
        if session.get("role") == "buyer":
            return redirect(url_for("buyer_dashboard"))
        if session.get("role") == "provider":
            return redirect(url_for("provider_dashboard"))
        return render_template("login.html")

    @app.post("/login")
    def login():
        email = text_value(request.form, "email").lower()
        password = request.form.get("password", "")
        role = text_value(request.form, "role")
        account = get_db().execute(
            "SELECT * FROM accounts WHERE email = ? AND role = ?", (email, role)
        ).fetchone()
        if account is None or not check_password_hash(account["password_hash"], password):
            return render_template(
                "login.html",
                error="Email, password, or account type doesn't match.",
                login_email=email,
                selected_role=role,
            ), 401
        session.clear()
        session["account_id"] = account["id"]
        session["role"] = account["role"]
        session["name"] = account["name"]
        return redirect(url_for("buyer_dashboard" if role == "buyer" else "provider_dashboard"))

    @app.post("/signup")
    def signup():
        name = text_value(request.form, "name")
        email = text_value(request.form, "email").lower()
        password = request.form.get("password", "")
        role = text_value(request.form, "role")

        def signup_error(message, status=400):
            return render_template(
                "login.html",
                error=message,
                form_mode="signup",
                selected_role=role,
                signup_name=name,
                signup_email=email,
            ), status

        if role not in {"buyer", "provider"}:
            return signup_error("Choose whether you are joining as a buyer or provider.")
        if not name or len(name) > 100:
            return signup_error("Enter your name (up to 100 characters).")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return signup_error("Enter a valid email address.")
        if len(password) < 8:
            return signup_error("Use a password with at least 8 characters.")

        connection = get_db()
        if connection.execute("SELECT id FROM accounts WHERE email = ?", (email,)).fetchone():
            return signup_error("An account with this email already exists. Sign in instead.", 409)
        cursor = connection.execute(
            "INSERT INTO accounts (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            (name, email, generate_password_hash(password), role),
        )
        connection.commit()
        session.clear()
        session["account_id"] = cursor.lastrowid
        session["role"] = role
        session["name"] = name
        return redirect(url_for("buyer_dashboard" if role == "buyer" else "provider_dashboard"))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    @app.get("/dashboard")
    def buyer_dashboard():
        if session.get("role") != "buyer":
            return redirect(url_for("index"))
        return render_template("index.html", account_name=session.get("name", "Buyer"))

    @app.get("/provider")
    def provider_dashboard():
        if session.get("role") != "provider":
            return redirect(url_for("index"))
        requirements = get_db().execute(
            """SELECT r.* FROM requirements AS r
               WHERE NOT EXISTS (
                   SELECT 1 FROM offers AS o
                   WHERE o.requirement_id = r.id AND o.selected = 1
               )
               ORDER BY r.id DESC"""
        ).fetchall()
        return render_template(
            "provider.html",
            account_name=session.get("name", "Provider"),
            requirements=[serialize_requirement(row) for row in requirements],
        )

    @app.get("/api/dashboard")
    def dashboard():
        if session.get("role") != "buyer":
            return error("Sign in as a buyer to view the dashboard.", 401)
        connection = get_db()
        requirements = connection.execute(
            "SELECT * FROM requirements WHERE owner_id = ? ORDER BY id DESC",
            (session["account_id"],),
        ).fetchall()
        if not requirements:
            return jsonify({"requirements": [], "requirement": None, "offers": [], "recommendation": None, "weights": WEIGHTS})

        requested_id = request.args.get("requirement_id", type=int)
        requirement = next(
            (row for row in requirements if row["id"] == requested_id), requirements[0]
        )
        offers = connection.execute(
            "SELECT * FROM offers WHERE requirement_id = ?", (requirement["id"],)
        ).fetchall()
        ranked_offers = [score_offer(requirement, offer, offers) for offer in offers]
        ranked_offers.sort(key=lambda offer: (-offer["score"], offer["price"]))
        return jsonify({
            "requirements": [serialize_requirement(row, session["account_id"]) for row in requirements],
            "requirement": serialize_requirement(requirement, session["account_id"]),
            "offers": ranked_offers,
            "recommendation": recommend_offer(requirement, ranked_offers),
            "weights": WEIGHTS,
        })

    @app.post("/api/requirements")
    def create_requirement():
        if session.get("role") != "buyer":
            return error("Sign in as a buyer to post a requirement.", 401)
        payload = request.get_json(silent=True) or {}
        category = text_value(payload, "category")
        description = text_value(payload, "description")
        location = text_value(payload, "location")
        deadline = text_value(payload, "deadline")
        features = list_value(payload.get("skills_features"))
        budget_min = number_value(payload.get("budget_min"))
        budget_max = number_value(payload.get("budget_max"))
        if not all((category, description, location, deadline)) or not features:
            return error("Complete every requirement field and add at least one skill or feature.")
        try:
            date.fromisoformat(deadline)
        except ValueError:
            return error("Enter a valid deadline.")
        if budget_min < 0 or budget_max <= 0 or budget_min > budget_max:
            return error("Enter a valid budget range.")

        connection = get_db()
        cursor = connection.execute(
            """INSERT INTO requirements
               (title, category, description, budget_min, budget_max, deadline,
                     location, skills_features, is_demo, owner_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                text_value(payload, "title") or category,
                category,
                description,
                budget_min,
                budget_max,
                deadline,
                location,
                json.dumps(features),
                session["account_id"],
            ),
        )
        connection.commit()
        requirement = connection.execute(
            "SELECT * FROM requirements WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
        return jsonify({"requirement": serialize_requirement(requirement)}), 201

    @app.delete("/api/requirements/<int:requirement_id>")
    def delete_requirement(requirement_id):
        if session.get("role") != "buyer":
            return error("Sign in as a buyer to delete a requirement.", 401)
        connection = get_db()
        requirement = connection.execute(
            "SELECT owner_id, is_demo FROM requirements WHERE id = ?", (requirement_id,)
        ).fetchone()
        if requirement is None:
            return error("Requirement not found.", 404)
        if requirement["owner_id"] != session["account_id"]:
            return error("You can only delete your own requirements.", 403)
        if requirement["is_demo"]:
            return error("The seeded demo requirement is protected.", 409)
        connection.execute(
            "DELETE FROM requirements WHERE id = ? AND owner_id = ? AND is_demo = 0",
            (requirement_id, session["account_id"]),
        )
        connection.commit()
        return jsonify({"deleted": True, "requirement_id": requirement_id})

    @app.post("/api/requirements/<int:requirement_id>/offers")
    def submit_offer(requirement_id):
        if session.get("role") != "provider":
            return error("Sign in as a provider to submit an offer.", 401)
        payload = request.get_json(silent=True) or {}
        provider_name = text_value(payload, "provider_name")
        proposal = text_value(payload, "proposal")
        experience = text_value(payload, "experience")
        skills = list_value(payload.get("skills_services"))
        price = number_value(payload.get("price"))
        delivery_days = number_value(payload.get("delivery_days"))
        if not all((provider_name, proposal, experience)) or not skills:
            return error("Add your name, proposal, experience, and at least one skill or service.")
        if price <= 0 or delivery_days <= 0:
            return error("Price and delivery time must be greater than zero.")

        connection = get_db()
        exists = connection.execute(
            "SELECT id FROM requirements WHERE id = ?", (requirement_id,)
        ).fetchone()
        if not exists:
            return error("That buyer requirement could not be found.", 404)
        cursor = connection.execute(
            """INSERT INTO offers
               (requirement_id, provider_name, price, delivery_days, proposal,
                experience, skills_services)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (requirement_id, provider_name, price, delivery_days, proposal, experience, json.dumps(skills)),
        )
        connection.commit()
        offer = connection.execute("SELECT * FROM offers WHERE id = ?", (cursor.lastrowid,)).fetchone()
        requirement = connection.execute(
            "SELECT * FROM requirements WHERE id = ?", (requirement_id,)
        ).fetchone()
        matching_offers = connection.execute(
            "SELECT * FROM offers WHERE requirement_id = ?", (requirement_id,)
        ).fetchall()
        return jsonify({"offer": score_offer(requirement, offer, matching_offers)}), 201

    @app.post("/api/requirements/<int:requirement_id>/preview")
    def preview_offer(requirement_id):
        if session.get("role") != "provider":
            return error("Sign in as a provider to preview an offer.", 401)
        payload = request.get_json(silent=True) or {}
        price = number_value(payload.get("price"))
        delivery_days = number_value(payload.get("delivery_days"))
        if price <= 0 or delivery_days <= 0:
            return error("Add a valid price and delivery time to preview your match.")

        connection = get_db()
        requirement = connection.execute(
            "SELECT * FROM requirements WHERE id = ?", (requirement_id,)
        ).fetchone()
        if requirement is None:
            return error("That buyer requirement could not be found.", 404)
        existing_offers = connection.execute(
            "SELECT * FROM offers WHERE requirement_id = ?", (requirement_id,)
        ).fetchall()
        draft_offer = {
            "id": -1,
            "requirement_id": requirement_id,
            "provider_name": text_value(payload, "provider_name") or session.get("name", "Provider"),
            "price": price,
            "delivery_days": delivery_days,
            "proposal": text_value(payload, "proposal"),
            "experience": text_value(payload, "experience"),
            "skills_services": json.dumps(list_value(payload.get("skills_services"))),
            "shortlisted": 0,
            "selected": 0,
        }
        match = score_offer(requirement, draft_offer, [*existing_offers, draft_offer])
        return jsonify({
            "score": match["score"],
            "budget_score": match["budget_score"],
            "delivery_score": match["delivery_score"],
            "relevance_score": match["relevance_score"],
            "text_similarity_score": match["text_similarity_score"],
            "matched_features": match["matched_features"],
            "feature_count": match["feature_count"],
        })

    @app.post("/api/offers/<int:offer_id>/shortlist")
    def toggle_shortlist(offer_id):
        if session.get("role") != "buyer":
            return error("Sign in as a buyer to shortlist offers.", 401)
        connection = get_db()
        offer = connection.execute(
            """SELECT o.* FROM offers AS o
               JOIN requirements AS r ON r.id = o.requirement_id
               WHERE o.id = ? AND r.owner_id = ?""",
            (offer_id, session["account_id"]),
        ).fetchone()
        if offer is None:
            return error("Offer not found.", 404)
        shortlisted = 0 if offer["shortlisted"] else 1
        connection.execute("UPDATE offers SET shortlisted = ? WHERE id = ?", (shortlisted, offer_id))
        connection.commit()
        return jsonify({"shortlisted": bool(shortlisted)})

    @app.post("/api/offers/<int:offer_id>/select")
    def select_offer(offer_id):
        if session.get("role") != "buyer":
            return error("Sign in as a buyer to select an offer.", 401)
        connection = get_db()
        offer = connection.execute(
            """SELECT o.* FROM offers AS o
               JOIN requirements AS r ON r.id = o.requirement_id
               WHERE o.id = ? AND r.owner_id = ?""",
            (offer_id, session["account_id"]),
        ).fetchone()
        if offer is None:
            return error("Offer not found.", 404)
        connection.execute(
            "UPDATE offers SET selected = 0 WHERE requirement_id = ?", (offer["requirement_id"],)
        )
        connection.execute("UPDATE offers SET selected = 1 WHERE id = ?", (offer_id,))
        connection.commit()
        return jsonify({"selected": True, "offer_id": offer_id})

    return app


def get_db():
    if "database" not in g:
        g.database = sqlite3.connect(current_app.config["DATABASE"], timeout=15)
        g.database.row_factory = sqlite3.Row
        g.database.execute("PRAGMA foreign_keys = ON")
    return g.database


def initialize_database():
    database_path = Path(current_app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    schema = (BASE_DIR / "schema.sql").read_text(encoding="utf-8")
    connection.executescript(schema)
    demo_accounts = [
        ("Demo Buyer", "buyer@reversemarket.demo", "buyer1234", "buyer"),
        ("Demo Provider", "provider@reversemarket.demo", "provider1234", "provider"),
    ]
    for name, email, password, role in demo_accounts:
        exists = connection.execute("SELECT id FROM accounts WHERE email = ?", (email,)).fetchone()
        if exists is None:
            connection.execute(
                "INSERT INTO accounts (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                (name, email, generate_password_hash(password), role),
            )
    demo_buyer = connection.execute(
        "SELECT id FROM accounts WHERE email = ?", ("buyer@reversemarket.demo",)
    ).fetchone()
    requirement_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(requirements)").fetchall()
    }
    if "owner_id" not in requirement_columns:
        connection.execute(
            "ALTER TABLE requirements ADD COLUMN owner_id INTEGER REFERENCES accounts(id)"
        )
    connection.execute(
        "UPDATE requirements SET owner_id = ? WHERE owner_id IS NULL", (demo_buyer["id"],)
    )
    demo = connection.execute(
        "SELECT id, budget_max, deadline FROM requirements WHERE is_demo = 1"
    ).fetchone()
    if demo is not None and date.fromisoformat(demo["deadline"]) < date.today():
        connection.execute(
            "UPDATE requirements SET deadline = ? WHERE id = ?",
            ((date.today() + timedelta(days=30)).isoformat(), demo["id"]),
        )
    if demo is None:
        requirement_id = connection.execute(
            """INSERT INTO requirements
               (title, category, description, budget_min, budget_max, deadline,
                     location, skills_features, is_demo, owner_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                "College Event Website",
                "Website Development",
                "Create a polished, mobile-first website for the annual college festival. Students should be able to explore the schedule, register for events, and find venue information. The team needs simple admin updates before launch.",
                60000,
                100000,
                (date.today() + timedelta(days=30)).isoformat(),
                "Remote",
                json.dumps([
                    "Responsive design", "Event registration", "Schedule and lineup",
                    "Admin content updates", "Mobile-first experience",
                ]),
                demo_buyer["id"],
            ),
        ).lastrowid
        demo_offers = [
            (
                "Northstar Digital",
                82000,
                14,
                "We will design and build a responsive festival website with an event registration flow, searchable schedule, venue details, and a simple admin area for content updates. Includes launch support and two review rounds.",
                "6 years building event and education websites; 28 launches delivered.",
                ["Responsive design", "Event registration", "Schedule and lineup", "Admin content updates", "Mobile-first experience", "Web development"],
            ),
            (
                "PixelForge Studio",
                68000,
                24,
                "A lively, accessible student-first site with registration forms, event schedule, venue information, and a lightweight content editor. We can begin this week and share progress every few days.",
                "4 years of web design and development for campus groups and nonprofits.",
                ["Responsive design", "Event registration", "Schedule and lineup", "Mobile-first experience", "Accessibility", "Web development"],
            ),
            (
                "CampusCode Co.",
                96000,
                10,
                "Our team can deliver a custom festival experience with a schedule, registration, venue guide, and admin content updates. Includes analytics setup and handover training for student organizers.",
                "8 years in full-stack development with a dedicated delivery lead.",
                ["Responsive design", "Event registration", "Schedule and lineup", "Admin content updates", "Mobile-first experience", "Analytics", "Web development"],
            ),
            (
                "WebNest Collective",
                54000,
                18,
                "We offer a lean event site package with a responsive layout, event listings, registration links, schedule, and venue details. The team can adapt an existing CMS so organizers can make updates.",
                "3 years creating websites for student societies and community events.",
                ["Responsive design", "Event registration", "Schedule and lineup", "Admin content updates", "CMS", "Web development"],
            ),
        ]
        connection.executemany(
            """INSERT INTO offers
               (requirement_id, provider_name, price, delivery_days, proposal,
                experience, skills_services)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (requirement_id, name, price, days, proposal, experience, json.dumps(skills))
                for name, price, days, proposal, experience, skills in demo_offers
            ],
        )
    elif demo["budget_max"] < 10000:
        connection.execute(
            "UPDATE requirements SET budget_min = budget_min * 100, budget_max = budget_max * 100 WHERE id = ?",
            (demo["id"],),
        )
        connection.execute(
            "UPDATE offers SET price = price * 100 WHERE requirement_id = ?",
            (demo["id"],),
        )
    connection.commit()
    connection.close()


def score_offer(requirement, offer, offer_pool=None):
    minimum = requirement["budget_min"]
    maximum = requirement["budget_max"]
    price = offer["price"]
    if minimum <= price <= maximum or price < minimum:
        budget_score = 100.0
    else:
        budget_score = max(0.0, 100.0 * (1 - (price - maximum) / max(maximum, 1)))

    days_left = max(0, (date.fromisoformat(requirement["deadline"]) - date.today()).days)
    delivery_score = 100.0 if offer["delivery_days"] <= days_left else (
        100.0 * days_left / offer["delivery_days"] if offer["delivery_days"] else 0.0
    )

    features = json.loads(requirement["skills_features"])
    services = json.loads(offer["skills_services"])
    provider_text = " ".join([*services, offer["proposal"], offer["experience"]]).lower()
    provider_terms = set(words(provider_text))
    matched_features = sum(
        1 for feature in features
        if feature.lower() in provider_text
        or len(set(words(feature)) & provider_terms) >= max(1, len(words(feature)) - 1)
    )
    feature_score = 100.0 * matched_features / len(features) if features else 0.0
    category_terms = words(requirement["category"])
    category_score = 100.0 if category_terms and any(term in provider_terms for term in category_terms) else 0.0
    requirement_text = " ".join([
        requirement["category"],
        requirement["description"],
        *features,
    ])
    text_similarity = tfidf_similarity(requirement_text, provider_text, offer_pool or [offer])
    relevance_score = 0.60 * feature_score + 0.25 * text_similarity + 0.15 * category_score
    total = (
        budget_score * WEIGHTS["budget"]
        + delivery_score * WEIGHTS["delivery"]
        + relevance_score * WEIGHTS["relevance"]
    )

    result = dict(offer)
    result["skills_services"] = json.loads(offer["skills_services"])
    result.update({
        "score": round(total, 1),
        "budget_score": round(budget_score, 1),
        "delivery_score": round(delivery_score, 1),
        "relevance_score": round(relevance_score, 1),
        "text_similarity_score": round(text_similarity, 1),
        "matched_features": matched_features,
        "feature_count": len(features),
        "days_left": days_left,
    })
    return result


def tfidf_similarity(requirement_text, provider_text, offer_pool):
    requirement_terms = words(requirement_text)
    provider_documents = [
        words(" ".join([
            *json.loads(item["skills_services"]),
            item["proposal"],
            item["experience"],
        ]))
        for item in offer_pool
    ]
    documents = [requirement_terms, *provider_documents]
    document_frequency = Counter(
        term for document in documents for term in set(document)
    )
    document_count = len(documents)
    inverse_document_frequency = {
        term: log((1 + document_count) / (1 + frequency)) + 1
        for term, frequency in document_frequency.items()
    }

    def vectorize(terms):
        frequencies = Counter(terms)
        return {
            term: (1 + log(frequency)) * inverse_document_frequency[term]
            for term, frequency in frequencies.items()
        }

    requirement_vector = vectorize(requirement_terms)
    provider_vector = vectorize(words(provider_text))
    shared_terms = requirement_vector.keys() & provider_vector.keys()
    dot_product = sum(requirement_vector[term] * provider_vector[term] for term in shared_terms)
    requirement_length = sqrt(sum(weight * weight for weight in requirement_vector.values()))
    provider_length = sqrt(sum(weight * weight for weight in provider_vector.values()))
    if not requirement_length or not provider_length:
        return 0.0
    return 100.0 * dot_product / (requirement_length * provider_length)


def recommend_offer(requirement, offers):
    if not offers:
        return None
    best = offers[0]
    if best["budget_score"] >= 100:
        budget_reason = f"{format_inr(best['price'])} is within your budget"
    else:
        budget_reason = f"Budget compatibility is {best['budget_score']}%"
    if best["delivery_score"] >= 100:
        delivery_reason = f"{best['delivery_days']}-day delivery fits the deadline"
    else:
        delivery_reason = f"Delivery compatibility is {best['delivery_score']}%"
    reasons = [
        budget_reason,
        delivery_reason,
        f"Matches {best['matched_features']} of {best['feature_count']} requested features",
    ]
    return {
        "offer_id": best["id"],
        "provider_name": best["provider_name"],
        "score": best["score"],
        "summary": f"{best['provider_name']} has the highest weighted match at {best['score']}/100.",
        "reasons": reasons,
        "method": "Brief/offer TF-IDF similarity combined with feature, budget, and delivery fit.",
    }


def words(value):
    return [word for word in re.findall(r"[a-z0-9]+", value.lower()) if word not in STOP_WORDS]


def format_inr(value):
    amount = int(round(float(value)))
    digits = str(abs(amount))
    if len(digits) > 3:
        groups = [digits[-3:]]
        digits = digits[:-3]
        while digits:
            groups.append(digits[-2:])
            digits = digits[:-2]
        digits = ",".join(reversed(groups))
    return f"₹{'-' if amount < 0 else ''}{digits}"


def serialize_requirement(requirement, account_id=None):
    result = dict(requirement)
    result["skills_features"] = json.loads(requirement["skills_features"])
    if account_id is not None:
        result["can_delete"] = requirement["owner_id"] == account_id and not requirement["is_demo"]
    return result


def list_value(value):
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, list):
        values = value
    else:
        values = []
    return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


def number_value(value):
    try:
        number = float(value)
        return number if number >= 0 else -1
    except (TypeError, ValueError):
        return -1


def text_value(payload, key):
    value = payload.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def error(message, status=400):
    return jsonify({"error": message}), status


app = create_app()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
