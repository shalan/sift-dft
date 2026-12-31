"""SiFT (Silicon Fault Test): design-for-test steps and checks for sipath.

Load it from a design file (``plugins: [sipath_sift]``) or install the
package (``sipath.plugins`` entry point). It registers:

* steps ``sift_prep`` (after synth), ``sift_scan`` (after floorplan), ``sift_stitch`` (after place),
  ``sift_atpg`` and ``sift_replay`` (after signoff);
* the signoff checks ``sift_chain``, ``sift_equiv`` and ``sift_timing`` (required);
* checks in the run's verdict: ``sift_test_coverage`` and ``sift_tdf_coverage`` (sift_atpg), ``sift_scan_replay``,
  the other replays and ``sift_test_time`` (sift_replay);
* a "DFT" section in sipath's run report;
* scores ``sift_shortest_chains``, ``sift_best_coverage``, ``sift_least_test_time`` and ``sift_done`` (the
  default of SiFT's tool steps);
* the design-file section ``extensions.sift``;
* the template ``openframe_sift`` (``sipath new <dir> --template openframe_sift``).
"""
# Registration. sipath fingerprints a step by its module and what that module imports; this file is on the way to
# every module, so it counts, but its own imports are not followed (sipath #221): a change to the report does not
# run layout again.
from . import atpg, checks, chip, chip_timing, config, openframe, replay, runreport, steps  # noqa: F401

__version__ = "0.1.0"
