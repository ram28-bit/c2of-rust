"""Stratified CRUST-Bench subset selection + manifest."""
from __future__ import annotations
import json
import os
import random
import re
from collections import defaultdict
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional

from analyzer.c_parser import parse_c_project
from harness.task import Task, discover_tasks, load_task

FEATURES = ("pointer_heavy", "manual_memory", "string_parsing", "algorithmic_numeric")


def size_bucket(n_units: int) -> str:
    return "small" if n_units <= 8 else ("medium" if n_units <= 20 else "large")


@dataclass
class TaskInfo:
    name: str
    path: str
    n_units: int
    n_function_units: int
    size_bucket: str
    primary_feature: str
    feature_scores: Dict[str, float]


def feature_scores(c_text: str) -> Dict[str, float]:
    lines = max(1, c_text.count("\n") + 1)
    per100 = lambda n: 100.0 * n / lines
    ptr = len(re.findall(r"\w\s*\*+\s*\w", c_text)) + 2 * len(re.findall(r"->", c_text))
    mem = 3 * len(re.findall(r"\b(?:malloc|calloc|realloc|free|memcpy|memset|memmove)\s*\(", c_text))
    strs = (2 * len(re.findall(r"\b(?:strlen|strcpy|strncpy|strcmp|strncmp|strchr|strstr|strtok|sscanf|sprintf|snprintf|isdigit|isalpha|isspace|atoi|strtol)\s*\(", c_text))
            + len(re.findall(r"\bchar\s*\*", c_text)))
    num = (3 * len(re.findall(r"\b(?:sqrt|pow|sin|cos|tan|exp|log|floor|ceil|fabs)\s*\(", c_text)) + c_text.count("math.h") * 5
           + len(re.findall(r"[%<>]=?\s*\w+\s*\)?\s*[{;]", c_text)) // 4 + len(re.findall(r"\b(?:for|while)\b", c_text)) // 2)
    return {"pointer_heavy": per100(ptr), "manual_memory": per100(mem), "string_parsing": per100(strs), "algorithmic_numeric": per100(num)}


def analyse_task(task: Task) -> TaskInfo:
    proj = parse_c_project(task.c_dir)
    text = ""
    for rel in proj.files:
        text += _slurp(os.path.join(task.c_dir, rel)) + "\n"
    sc = feature_scores(text)
    primary = max(FEATURES, key=lambda f: (sc[f], -FEATURES.index(f)))
    nf = sum(1 for u in proj.units.values() if u.kind == "function")
    return TaskInfo(task.name, task.root, len(proj.units), nf, size_bucket(len(proj.units)), primary, {k: round(v, 3) for k, v in sc.items()})


def select_subset(infos: List[TaskInfo], n_repos: int, seed: int = 42) -> List[TaskInfo]:
    """Deterministic stratified sample: round-robin over (size_bucket x primary_feature) strata."""
    strata: Dict[tuple, List[TaskInfo]] = defaultdict(list)
    for i in sorted(infos, key=lambda x: x.name):
        strata[(i.size_bucket, i.primary_feature)].append(i)
    rng = random.Random(seed)
    keys = sorted(strata)
    for k in keys:
        rng.shuffle(strata[k])
    rng.shuffle(keys)
    chosen: List[TaskInfo] = []
    while len(chosen) < min(n_repos, len(infos)):
        progressed = False
        for k in keys:
            if strata[k] and len(chosen) < n_repos:
                chosen.append(strata[k].pop())
                progressed = True
        if not progressed:
            break
    return sorted(chosen, key=lambda x: x.name)


def save_manifest(path: str, chosen: List[TaskInfo], seed: int, n_requested: int, data_dir: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"seed": seed, "n_requested": n_requested, "data_dir": data_dir, "tasks": [asdict(c) for c in chosen]}, fh, indent=2)


def load_manifest(path: str) -> List[TaskInfo]:
    with open(path) as fh:
        raw = json.load(fh)
    return [TaskInfo(**t) for t in raw["tasks"]]


def build_manifest(data_dir: str, n_repos: int, manifest_path: str, seed: int = 42, force: bool = False) -> List[TaskInfo]:
    if os.path.exists(manifest_path) and not force:
        return load_manifest(manifest_path)
    tasks = discover_tasks(data_dir)
    if not tasks:
        raise FileNotFoundError(f"no CRUST-Bench tasks found under {data_dir} (expected <task>/cproject + <task>/rbench)")
    infos = [analyse_task(t) for t in tasks]
    chosen = select_subset(infos, n_repos, seed)
    save_manifest(manifest_path, chosen, seed, n_repos, data_dir)
    return chosen


def _slurp(path):
    with open(path, "r", errors="replace") as fh:
        return fh.read()
