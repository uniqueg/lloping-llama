"""Check GitHub repositories against an organization's repository policy.

The engine reads a policy spec (YAML, validated by the JSON Schema in
``schema/``), runs one typed check per item and repository and reports one
result per pair. It only reads: GitHub REST GET requests through ``gh`` and
GET requests to public APIs.
"""

__version__ = "0.1.0"
