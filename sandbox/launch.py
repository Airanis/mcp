"""Runs main.py as the person's code: limits first, then the code, then what it left to show.

Started by runner.py as the run's own account, in its folder. Like a notebook, the value of the last line is shown
and open matplotlib figures are saved, so a model that forgets print() or savefig() still gets its result."""
import ast
import os
import resource
import sys

memory, seconds = int(sys.argv[1]), int(sys.argv[2])
for what, limit in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_CPU, seconds + 1), (resource.RLIMIT_CORE, 0),
                    (resource.RLIMIT_FSIZE, 64 * 1024 * 1024), (resource.RLIMIT_NOFILE, 256), (resource.RLIMIT_NPROC, 64)):
    hard = resource.getrlimit(what)[1]
    limit = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
    resource.setrlimit(what, (limit, limit))
try:                                             # out of memory: this process goes first, never the runner
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")
except OSError:
    pass

sys.path.insert(0, os.getcwd())
sys.argv = ["main.py"]
source = open("main.py", encoding="utf-8").read()
tree = ast.parse(source, "main.py")
last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
space = {"__name__": "__main__", "__file__": "main.py", "__builtins__": __builtins__}


def figures():
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is not None:
        for n in plt.get_fignums():
            name = f"figure-{n}.png"
            if not os.path.exists(name) and not any(f.endswith((".png", ".svg", ".pdf", ".jpg")) and
                                                    f not in given for f in os.listdir(".")):
                plt.figure(n).savefig(name, dpi=130, bbox_inches="tight")


given = set(os.listdir("."))
exec(compile(tree, "main.py", "exec"), space)
if last is not None:
    value = eval(compile(ast.Expression(last.value), "main.py", "eval"), space)
    if value is not None:
        print(value)
figures()
