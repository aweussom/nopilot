"""Let any Python the model runs import the toolbox's packages, after its own.

Why: a project's interpreter has the project's packages and usually no pytest. The harness puts this directory on PYTHONPATH; Python imports sitecustomize at start, and this adds the toolbox's site-packages at the END of sys.path, so the project's own versions always win and the toolbox only fills what is missing. Only for the same Python minor version, since compiled packages do not cross versions.
"""
import os
import sys

toolbox_site = os.environ.get("NOPILOT_TOOLBOX_SITE", "")
same_version = os.path.basename(os.path.dirname(toolbox_site)) == "python%d.%d" % sys.version_info[:2]
if toolbox_site and same_version and toolbox_site not in sys.path:
    sys.path.append(toolbox_site)
