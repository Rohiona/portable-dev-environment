"""Deterministic editorial labels. Verification, priority and the user's decision stay separate."""

from collections import Counter
import re

from . import evidence, nine, results
from .core import require

CATEGORIES = {"MUST": "MUST", "IMO": "IMO", "PROPOSAL": "PROPOSAL", "NITS": "NITS", "CHECK": "要確認"}
RULES = [
    ("A・C・D", "MUST", f"{nine.LABELS['A']}・セキュリティ・性能。修正が必要と裏付けられる場合"),
    ("B", "IMO", "潜在的な不具合。発生条件を明示し、予防策を相談する"),
    ("E・F・G", "IMO / PROPOSAL", "設計上の意見は IMO、具体的な改善案は PROPOSAL"),
    ("H・I", "IMO", "インターフェースの制約やテストで確認すべき点を相談する"),
    ("J", "NITS", "キーボード操作・読み上げ・視認性などの改善案"),
    ("保留", "要確認", "修正依頼の根拠が足りない場合や観点を特定できない場合"),
]
# Only old reviews lack a separate accessibility decision. Never backfill their view ledger.
ACCESS = re.compile(r"キーボード|マウスを使わ|読み上げ|スクリーンリーダー|支援技術|フォーカスでき|"
                    r"色のコントラスト|色覚|色だけで|(?:背景色|色|模様|透明な部分).{0,35}(?:見分け|識別しにく)")
PROPOSAL = re.compile(r"切り出|集約|一本化|分離|分け|共通化|まとめ|統合|独立したモジュール|共通.{0,12}に移")


def category(axis, *, endorsed, concrete):
    if axis in ("A", "C", "D"):
        return "MUST" if endorsed else "CHECK"
    if axis in ("E", "F", "G"):
        return "PROPOSAL" if concrete else "IMO"
    if axis in ("B", "H", "I"):
        return "IMO"
    if axis == "J":
        return "NITS"
    return "CHECK"


def classify(topic, cells, assessment, view_count):
    """Use linked judgments, never the wording/choice submitted by the comment writer."""
    counts = Counter(c["axis"] for c in cells)
    axes = sorted(counts, key=lambda k: (-counts[k], k))
    main = axes[0] if axes else "—"
    finding = "category" in topic
    original = topic.get("text") or topic.get("title") or ""
    verified = topic.get("category") == results.CONFIRMED
    verified_note = assessment.get("value") == "指摘する"
    proof = assessment.get("correction")
    legacy_j = view_count == 9 and main not in ("C", "D") and ACCESS.search(original)
    reason = "関連する判定が最も多い観点を使用。同数の場合は観点の記号順。"
    if proof and not topic.get("mockBlocked"):
        # These are separately recorded primary observations, not an instruction to
        # relabel a row. A change in wording alone never upgrades a concern.
        main = "A"
        reason = "独立検証で操作と保存結果の食い違いが判明したため、訂正後の根拠で分類。"
    elif main in ("A", "B", "H") and counts["J"] == counts[main]:
        main = "J"
        reason = "アクセシビリティと操作への影響が同数のため、J に分類。"
    elif legacy_j:
        main = "J"
        reason = "旧記録の相談文にある操作方法・視認性の記述から推定。J の再評価は未実施。"
    if topic.get("mockBlocked"):
        reason = topic.get("reason") or "検証結果にモックが影響した可能性があります。"
        return dict(primary=main, axisName=nine.LABELS.get(main, "観点未特定"),
                    axes=[nine.LABELS[k] for k in axes], category="CHECK", mockBlocked=True,
                    basis=reason + "　実際の処理で再検証するまで、区分は「要確認」に固定します。")
    endorsed = verified or (not finding and verified_note and
                            (assessment.get("fact") == "成立" or bool(proof)))
    if assessment and (not verified_note or assessment.get("fact") == "反証"):
        endorsed = False
    concrete = bool(PROPOSAL.search(original + " " + (topic.get("fix") or "") +
                                    " " + assessment.get("reason", "")))
    label = category(main, endorsed=endorsed, concrete=concrete)
    if finding and topic["category"] == evidence.REFUTED:
        label = "CHECK"
        reason = "検証で反証されたため、修正依頼にしません。"
    elif label == "CHECK":
        reason = "修正を必須とする根拠が不足しています。" if axes else "対応する観点を特定できません。"
    elif main == "B":
        reason = "条件がそろったときのリスクとして、予防策を相談します。"
    elif label == "PROPOSAL":
        reason = "設計の改善案があります。対応する時期と要否は作者に委ねます。"
    elif label == "MUST" and not proof:
        reason = "現行の問題について修正を求める根拠があります。"
    require(label in CATEGORIES, "コメント区分が不正です。")
    return dict(primary=main, axisName=nine.LABELS.get(main, "観点未特定"),
                axes=[nine.LABELS[k] for k in axes], category=label, basis=reason)
