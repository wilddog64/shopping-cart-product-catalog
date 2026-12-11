"""Check the rendered base does not expose a NodePort."""

import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


def rendered_documents():
    output = subprocess.check_output(
        ["kubectl", "kustomize", "k8s/base"], cwd=ROOT, text=True
    )
    return [doc for doc in yaml.safe_load_all(output) if doc is not None]


def contains_node_port(value):
    if isinstance(value, dict):
        return "nodePort" in value or any(contains_node_port(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_node_port(v) for v in value)
    return False


def test_no_nodeport():
    for doc in rendered_documents():
        assert doc.get("spec", {}).get("type") != "NodePort"
        assert not contains_node_port(doc)


def test_clusterip_service_remains():
    services = [
        doc for doc in rendered_documents()
        if doc.get("kind") == "Service"
        and doc.get("metadata", {}).get("name") == "product-catalog"
    ]
    assert len(services) == 1
    spec = services[0]["spec"]
    assert spec.get("type", "ClusterIP") == "ClusterIP"
    # Port list from origin/main's product-catalog Service.
    assert spec["ports"] == [
        {"name": "http", "port": 8082, "targetPort": "http", "protocol": "TCP"}
    ]
