# OpsGuard anomaly and root-cause models

These are experimental incident triage aids. Train from the repository root
with the v3 instructions in docs/BENCHMARKS.md. Use only trusted local joblib
files. The measured environment used scikit-learn 1.9.1 and joblib 1.6.0.

* anomaly.joblib stores per-service Isolation Forests, error vocabulary,
  normal window counts and validation-selected thresholds. Normal data
  comes from training baselines and complete pre-fault windows. Unknown
  services have no fitted forest. The detector requires two consecutive
  anomalous windows on one service.
* root-cause.joblib stores a binary candidate ranker and a case category
  classifier. Training uses 178 labelled faults from datagen and Sock Shop,
  806 candidate rows and leave-one-out retrieval. Seed 42. The highest
  validation top-1 count wins, with grid order breaking ties. The selected
  depth-three gradient boosting model used 50 trees at learning rate 0.05.
  The category random forest uses 200 trees.
* With the simple detector the ranker got 21/36 and 55/80 correct. With
  Isolation Forest it got 15/36 and 51/80. Isolation Forest missed six
  original faults. The second test set covers only datagen. See the
  benchmark tables for uncertainty, category results and ablations.

Offline diagnosis uses recorded windows beyond the trigger. The live
incident detail view uses recent events only and fills missing metric,
BARO and retrieval features with zero. Scores are uncalibrated and service
scores need not sum to one. Neither environment establishes performance
on new production systems. Do not automate remediation from these scores.
