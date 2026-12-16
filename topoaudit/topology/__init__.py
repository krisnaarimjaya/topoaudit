"""
Topology validation rules and registry for TopoAudit.
Importing this package automatically registers all built-in rules.
"""

from .base_rule import BaseTopologyRule, RuleMetadata
from .registry import RuleRegistry, load_rules_from_json, save_rules_to_json

# Import built-in rule modules to populate RuleRegistry
from . import rules_ogc  # noqa: F401
from . import rules_polygon  # noqa: F401
from . import rules_line  # noqa: F401
from . import rules_point  # noqa: F401
from . import rules_interlayer  # noqa: F401
from . import rules_interlayer_ext  # noqa: F401
from . import rules_morphology  # noqa: F401
from . import rules_attribute  # noqa: F401

__all__ = [
    "BaseTopologyRule",
    "RuleMetadata",
    "RuleRegistry",
    "load_rules_from_json",
    "save_rules_to_json",
]
