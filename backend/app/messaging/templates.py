"""Print the WhatsApp templates to submit to Meta: ``python -m app.messaging.templates``."""

import json

from app.agent.templates import TEMPLATES
from app.core.config import get_settings
from app.messaging.providers import whatsapp_template, whatsapp_template_body
from app.models.schema import Language

FOOTER = "Reply STOP to opt out"


def templates_to_submit() -> list[dict[str, object]]:
    """Every message we may have to send before the customer has written."""
    settings = get_settings()
    result: list[dict[str, object]] = []
    for key in [k for k in TEMPLATES if k.startswith("opener_")] + ["reminder"]:
        for language in Language:
            sent_as = whatsapp_template(settings, key, language, "boAt", "DLVC200100001")
            result.append(
                {
                    "name": sent_as["name"],
                    "language": sent_as["language"]["code"],
                    "category": "UTILITY",
                    "components": [
                        {
                            "type": "BODY",
                            "text": whatsapp_template_body(key, language),
                            "example": {"body_text": [["boAt", "DLVC200100001"]]},
                        },
                        {"type": "FOOTER", "text": FOOTER},
                    ],
                }
            )
    return result


if __name__ == "__main__":
    print(json.dumps(templates_to_submit(), ensure_ascii=False, indent=2))
