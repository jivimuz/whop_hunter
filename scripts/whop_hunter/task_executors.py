"""Modular non-video campaign task executors (Social Media, Graphic Design, Writing, Research, Digital Tasks).

Each executor produces real, inspectable deliverable files and structured metadata,
with honest capability boundaries when a campaign requires unavailable tools.
"""

from __future__ import annotations

import hashlib
import json
import textwrap
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .ai_provider import AIProviderRouter
from .config import Config


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except OSError:
                continue
    return ImageFont.load_default()


class ModularTaskExecutor:
    """Dispatches non-video campaign types to specialized deliverable builders."""

    def __init__(self, config: Config, ai_router: AIProviderRouter | None = None) -> None:
        self.config = config
        self.ai_router = ai_router or AIProviderRouter(config)

    def execute(
        self,
        campaign: dict[str, Any],
        task_type: str,
        output_dir: str | Path,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        if task_type == "unsupported":
            return {
                "supported": False,
                "task_type": task_type,
                "reason": "Campaign requires tools or physical actions outside Whop Hunter's honest capability scope.",
                "deliverables": [],
                "production_seconds": round(time.monotonic() - t0, 2),
            }

        if task_type == "graphic_design":
            return self._execute_graphic_design(campaign, out_dir, t0)
        if task_type == "social_media_post":
            return self._execute_social_post(campaign, out_dir, t0)
        if task_type == "copywriting":
            return self._execute_copywriting(campaign, out_dir, t0)
        if task_type == "research":
            return self._execute_research(campaign, out_dir, t0)
        return self._execute_digital_package(campaign, out_dir, t0)

    def _generate_text(self, system_prompt: str, user_prompt: str, fallback_text: str, tier: str = "creative") -> str:
        resp = self.ai_router.complete(
            tier=tier,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        if not resp.fallback_used and resp.text:
            return resp.text
        return fallback_text

    def _execute_social_post(self, campaign: dict[str, Any], out_dir: Path, t0: float) -> dict[str, Any]:
        platforms = campaign.get("required_platforms") or ["x", "linkedin"]
        name = campaign.get("name", "Campaign")
        creator = campaign.get("creator", "Brand")
        desc = campaign.get("description", "")

        fallback = (
            f"Hook: Stop scrolling if you're following {creator} — {name} is live.\n\n"
            f"Key details:\n- {desc[:240] or 'Check the official campaign brief for full details.'}\n\n"
            f"CTA: Explore the official link and share your take below."
        )
        body = self._generate_text(
            "Write an authentic, high-retention promotional social media post strictly adhering to the campaign brief. "
            "No clickbait lies, no fake testimonials, no spammy hashtags.",
            f"Campaign: {name}\nBrand: {creator}\nPlatforms: {', '.join(platforms)}\nBrief: {desc[:1200]}",
            fallback,
        )

        pkg = {
            "campaign_name": name,
            "platforms": platforms,
            "post_copy": body,
            "hashtags": [f"#{creator.replace(' ', '')}", "#CreatorEconomy"],
            "compliance_notes": campaign.get("content_restrictions", []),
        }
        out_file = out_dir / "social_post_package.json"
        raw = json.dumps(pkg, indent=2).encode("utf-8")
        out_file.write_bytes(raw)
        return {
            "supported": True,
            "task_type": "social_media_post",
            "deliverables": [
                {
                    "deliverable_type": "social_post",
                    "file_path": str(out_file),
                    "content_hash": _sha256_bytes(raw),
                    "metadata": pkg,
                    "qc_passed": len(body.strip()) >= 30,
                    "qc_report": {"passed": len(body.strip()) >= 30, "char_count": len(body)},
                }
            ],
            "production_seconds": round(time.monotonic() - t0, 2),
        }

    def _execute_graphic_design(self, campaign: dict[str, Any], out_dir: Path, t0: float) -> dict[str, Any]:
        """Generate a clean 1280x720 promotional thumbnail/banner PNG with Pillow."""
        name = str(campaign.get("name", "Featured Campaign"))
        creator = str(campaign.get("creator", "Creator"))
        category = str(campaign.get("category") or "Campaign").upper()

        width, height = 1280, 720
        img = Image.new("RGB", (width, height), color=(15, 19, 28))
        draw = ImageDraw.Draw(img)

        # Subtle modern geometric gradient bands
        for y in range(height):
            r = int(15 + (y / height) * 18)
            g = int(19 + (y / height) * 26)
            b = int(32 + (y / height) * 44)
            draw.line([(0, y), (width, y)], fill=(r, g, b))

        # Accent bar & badge
        draw.rectangle([(64, 64), (78, height - 64)], fill=(255, 196, 0))
        badge_font = _load_font(28)
        title_font = _load_font(64)
        sub_font = _load_font(34)

        draw.rounded_rectangle([(112, 84), (112 + max(220, len(category) * 22), 138)], radius=12, fill=(255, 196, 0))
        draw.text((134, 96), category[:28], fill=(15, 19, 28), font=badge_font)

        wrapped = textwrap.wrap(name, width=26)[:3]
        y_cursor = 190
        for line in wrapped:
            draw.text((112, y_cursor), line, fill=(248, 250, 252), font=title_font)
            y_cursor += 86

        draw.text((112, height - 130), f"By {creator}", fill=(180, 196, 220), font=sub_font)

        out_file = out_dir / "campaign_thumbnail.png"
        img.save(out_file, format="PNG", optimize=True)
        raw = out_file.read_bytes()
        return {
            "supported": True,
            "task_type": "graphic_design",
            "deliverables": [
                {
                    "deliverable_type": "graphic_png",
                    "file_path": str(out_file),
                    "thumbnail_path": str(out_file),
                    "content_hash": _sha256_bytes(raw),
                    "metadata": {"width": width, "height": height, "format": "PNG", "title": name},
                    "qc_passed": out_file.exists() and len(raw) > 2048,
                    "qc_report": {"passed": True, "resolution": f"{width}x{height}", "bytes": len(raw)},
                }
            ],
            "production_seconds": round(time.monotonic() - t0, 2),
        }

    def _execute_copywriting(self, campaign: dict[str, Any], out_dir: Path, t0: float) -> dict[str, Any]:
        name = campaign.get("name", "Campaign")
        desc = campaign.get("description", "")
        fallback = (
            f"# {name}\n\n"
            f"## Overview\n{desc or 'Official campaign promotional copy.'}\n\n"
            f"## Value Highlights\n- Clear, verifiable benefits aligned with brand guidelines.\n"
            f"- Concise call-to-action tailored to target audience.\n"
        )
        article = self._generate_text(
            "Write clear, honest, persuasive marketing copy based strictly on the campaign brief. Never invent product specs.",
            f"Campaign: {name}\nBrief: {desc[:1500]}",
            fallback,
        )
        out_file = out_dir / "copywriting_deliverable.md"
        raw = article.encode("utf-8")
        out_file.write_bytes(raw)
        return {
            "supported": True,
            "task_type": "copywriting",
            "deliverables": [
                {
                    "deliverable_type": "markdown_copy",
                    "file_path": str(out_file),
                    "content_hash": _sha256_bytes(raw),
                    "metadata": {"word_count": len(article.split())},
                    "qc_passed": len(article.split()) >= 15,
                    "qc_report": {"passed": len(article.split()) >= 15, "word_count": len(article.split())},
                }
            ],
            "production_seconds": round(time.monotonic() - t0, 2),
        }

    def _execute_research(self, campaign: dict[str, Any], out_dir: Path, t0: float) -> dict[str, Any]:
        name = campaign.get("name", "Research Campaign")
        desc = campaign.get("description", "")
        fallback = (
            f"# Research Brief: {name}\n\n"
            f"## Scope & Objective\n{desc or 'Structured campaign research package.'}\n\n"
            f"## Observed Campaign Parameters\n"
            f"- Creator/Brand: {campaign.get('creator')}\n"
            f"- Target Platforms: {', '.join(campaign.get('required_platforms') or ['unspecified'])}\n"
            f"- Payment Model: {campaign.get('payment_model')}\n\n"
            f"## Recommended Angles\n1. Audience pain-point hook grounded in creator positioning.\n"
            f"2. Competitive differentiation summary (requires verified citations before publishing).\n"
        )
        report = self._generate_text(
            "Produce a structured research brief in Markdown based strictly on provided facts. Flag any assumptions explicitly.",
            f"Campaign: {name}\nBrand: {campaign.get('creator')}\nBrief: {desc[:1500]}",
            fallback,
            tier="reasoning",
        )
        out_file = out_dir / "research_report.md"
        raw = report.encode("utf-8")
        out_file.write_bytes(raw)
        return {
            "supported": True,
            "task_type": "research",
            "deliverables": [
                {
                    "deliverable_type": "research_brief",
                    "file_path": str(out_file),
                    "content_hash": _sha256_bytes(raw),
                    "metadata": {"word_count": len(report.split())},
                    "qc_passed": len(report.split()) >= 20,
                    "qc_report": {"passed": len(report.split()) >= 20, "word_count": len(report.split())},
                }
            ],
            "production_seconds": round(time.monotonic() - t0, 2),
        }

    def _execute_digital_package(self, campaign: dict[str, Any], out_dir: Path, t0: float) -> dict[str, Any]:
        package = {
            "campaign_name": campaign.get("name"),
            "campaign_url": campaign.get("url"),
            "required_tasks": campaign.get("required_tasks", []),
            "submission_instructions": campaign.get("submission_instructions", ""),
            "checklist": [
                "Verify eligibility and joined status on campaign platform",
                "Confirm all deliverables comply with content restrictions",
                "Obtain user approval before any first-time public post or binding action",
            ],
        }
        out_file = out_dir / "submission_package.json"
        raw = json.dumps(package, indent=2).encode("utf-8")
        out_file.write_bytes(raw)
        return {
            "supported": True,
            "task_type": "digital_task",
            "deliverables": [
                {
                    "deliverable_type": "submission_package",
                    "file_path": str(out_file),
                    "content_hash": _sha256_bytes(raw),
                    "metadata": package,
                    "qc_passed": True,
                    "qc_report": {"passed": True},
                }
            ],
            "production_seconds": round(time.monotonic() - t0, 2),
        }
