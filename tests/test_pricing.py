import pytest

from dealabs_mcp.models import Deal
from dealabs_mcp.pricing import later_credits


def deal(title, price=100.0, **fields):
    fields = {"kind": "deal", **fields}
    return Deal(
        id="1", title=title, url="https://www.dealabs.com/bons-plans/x-1", price=price, **fields
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Montre (via ODR 100€)", [("rebate", 100)]),
        ("Montre (via ODR de 30€)", [("rebate", 30)]),
        ("Montre (Via 5,99€ d'ODR)", [("rebate", 5.99)]),
        ("Montre (via 50€ d’ODR sur facture)", [("rebate", 50)]),
        ("Montre (après ODR de 20€)", [("rebate", 20)]),
        ("Montre via ODR 20€", [("rebate", 20)]),
        ("Jeu (Via 6,99€ sur la Carte de Fidélité)", [("loyalty", 6.99)]),
        ("Jeu (via 30€ sur la carte)", [("loyalty", 30)]),
        ("Jeu (Via 117.25€ crédité sur la carte) - Hyper U (85)", [("loyalty", 117.25)]),
        ("Jeu (Via 50 € cagnotté)", [("loyalty", 50)]),
        ("Jeu (Sélection de magasins - via 30€ sur la carte)", [("loyalty", 30)]),
        ("Jeu (via 63,99€ en bon d'achat)", [("voucher", 63.99)]),
        ("Jeu (Via 100€ en Bons d'Achats)", [("voucher", 100)]),
        ("TV (via 1 000€ d'ODR)", [("rebate", 1000)]),
        ("TV (via 1\u202f000,50 € d'ODR)", [("rebate", 1000.5)]),
        ("Souris (via 40€ fidélité et 15€ ODR)", [("loyalty", 40), ("rebate", 15)]),
        (
            "Casque (via 15€ fidélité & 24,83€ en bon d'achat)",
            [("loyalty", 15), ("voucher", 24.83)],
        ),
        (
            "[Clients] Téléphone (Via 150€ de Bonus Reprise, 100€ d'ODR sur Facture & 100€ d'ODR)",
            [("trade_in", 150), ("rebate", 100), ("rebate", 100)],
        ),
        ("Téléphone (via 100€ de remise PayPal + ODR 200€)", [("rebate", 200)]),
        # the amount is unknown
        ("Casque (Via ODR de 30€ et avantage carte)", [("rebate", 30), ("loyalty", None)]),
        ("Montre (via remises fidélité)", [("loyalty", None)]),
        ("TV (via 20% en bon d'achat)", [("voucher", None)]),
    ],
)
def test_later_credits(title, expected):
    assert [(credit.kind, credit.amount) for credit in later_credits(title)] == expected


@pytest.mark.parametrize(
    "title",
    [
        "Carte graphique RTX 5070 à 900€",
        "Carte mère AMD (via coupon)",
        "Téléphone (Via Paiement Scalapay)",
        "Téléphone [Via PayPal]",
        "Téléphone (via carte bancaire)",
        "Lampe (vendeur tiers, via remise au panier)",
        "Abonnement 5€/mois (21.99€ après les 4 ans)",
        "Enregistreur (carte microSD de 64 Go incluse)",
        "Carte cadeau de 100€ à 85€",
        "Pack de lait remboursé à 100 % (achat jusqu'au 14/02)",
        "[Fidélité Flunch] Menu à 10€ (entrée + plat)",
        "",
        "(((",
    ],
)
def test_immediate_discounts_are_not_later_credits(title):
    assert later_credits(title) == []


@pytest.mark.parametrize(
    ("example", "expected"),
    [
        (deal("Jeu"), 100),
        (deal("Jeu", shipping_price=4.9), 104.9),
        (deal("Jeu (via 30€ sur la carte)", shipping_price=0), 130),
        (deal("Jeu (Via 6,99€ sur la Carte de Fidélité)", price=3), 9.99),
        (deal("Souris (via 40€ fidélité et 15€ ODR)", price=24.99), 79.99),
        (deal("Gratuit", price=0), 0),
        (deal("Casque (Via ODR de 30€ et avantage carte)"), None),
        (deal("Jeu (via 30€ sur la carte)", price=None), None),
    ],
)
def test_pay_now(example, expected):
    assert example.pay_now == expected


def test_vouchers_have_no_credits():
    voucher = deal("Code (via 30€ sur la carte)", price=None, kind="voucher")
    assert (voucher.later_credits, voucher.pay_now) == ([], None)
