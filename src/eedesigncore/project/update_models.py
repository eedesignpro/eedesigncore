"""Controls and previews for schematic and board updates."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from eedesigncore.common.base import KicadModel
from eedesigncore.mod.models import FootprintPlacement
from eedesigncore.pcb.models import Board
from eedesigncore.sch.models import Schematic


class PcbUpdateOptions(KicadModel):
    match_by_reference: bool = False
    replace_footprints: bool = True
    delete_extra_footprints: bool = False
    override_locks: bool = False
    update_fields: bool = True
    remove_extra_fields: bool = False
    transfer_symbol_groups: bool = False
    update_pad_nets: bool = True
    update_attributes: bool = True
    update_references: bool = True
    update_values: bool = True
    refresh_footprints: bool = False
    # Refresh only these references from the library, as KiCad's Update
    # Footprints from Library does for a selection. refresh_footprints refreshes all.
    refresh_references: list[str] = Field(default_factory=list)
    preserve_routed_contacts: bool = True
    # KiCad deletes a grouped footprint and takes it out of the group
    # (board_commit.cpp:352-373). False keeps the older blocker.
    delete_grouped_footprints: bool = False
    # KiCad reports a part it cannot replace or add, keeps the old footprint, and
    # applies the rest (board_netlist_updater.cpp:2156-2180). False blocks instead.
    skip_blocked_parts: bool = False
    # Carry on past assembly variants and schematic rule areas instead of blocking.
    # Board and footprint variant data is left as it is, a replaced or added footprint
    # gets no variant data, and rule-area placement and component classes are not
    # applied: a footprint gets only its symbol's Component Class field. Each one is
    # a warning in the plan. By default rule-area component classes apply, as in
    # KiCad. This option is not dialog parity; it serves a sync check of parts and
    # pad nets.
    leave_variants_and_rule_areas: bool = False

    @classmethod
    def kicad_dialog(cls, **changes: bool) -> PcbUpdateOptions:
        """Return the options that act as KiCad 10 Update PCB from Schematic does.

        The dialog defaults, plus the three KiCad behaviours the guarded defaults
        do not have: routed contacts may change, a grouped footprint may be
        deleted, and a blocked part is skipped. Pass a dialog check box as a
        keyword, for example ``delete_extra_footprints=True``.
        """
        settings: dict[str, bool] = {
            "preserve_routed_contacts": False,
            "delete_grouped_footprints": True,
            "skip_blocked_parts": True,
        }
        settings.update(changes)
        return cls.model_validate(settings)


class SchematicUpdateOptions(KicadModel):
    match_by_reference: bool = False
    update_references: bool = True
    update_footprints: bool = True
    update_values: bool = True
    update_net_names: bool = True
    update_attributes: bool = True
    update_other_fields: bool = True
    prefer_unit_swaps: bool = True
    prefer_pin_swaps: bool = True
    allow_unconstrained_pin_swaps: bool = False


class DesignUpdateChange(KicadModel):
    kind: str
    reference: str
    identity: str
    before: str | None = None
    after: str | None = None


class DesignUpdateIssue(KicadModel):
    code: str
    severity: Literal["warning", "error"]
    message: str
    identity: str = ""


class PcbUpdatePlan(KicadModel):
    source_signature: str
    board_signature: str
    library_signatures: dict[str, str]
    options: PcbUpdateOptions
    placements: dict[str, FootprintPlacement]
    uuid_seed: str
    changes: list[DesignUpdateChange]
    issues: list[DesignUpdateIssue]
    result_signature: str

    @property
    def blockers(self) -> list[DesignUpdateIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]


class PcbUpdateResult(KicadModel):
    board: Board
    changes: list[DesignUpdateChange] = Field(default_factory=list)
    issues: list[DesignUpdateIssue] = Field(default_factory=list)


class SchematicUpdatePlan(KicadModel):
    source_signature: str
    board_signature: str
    options: SchematicUpdateOptions
    uuid_seed: str
    changes: list[DesignUpdateChange]
    issues: list[DesignUpdateIssue]
    result_signatures: dict[str, str]
    result_board_signature: str

    @property
    def blockers(self) -> list[DesignUpdateIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]


class SchematicUpdateResult(KicadModel):
    board: Board
    documents: dict[str, Schematic]
    changes: list[DesignUpdateChange] = Field(default_factory=list)
    issues: list[DesignUpdateIssue] = Field(default_factory=list)

    @property
    def schematic(self) -> Schematic:
        if len(self.documents) != 1:
            raise ValueError("Select a document from the multi-sheet result.")
        return next(iter(self.documents.values()))
