"""
静态检查：RookieAI.py 里每个函数引用的「全局名字」是否真的定义了。

为什么需要它：`_PREVIEW_BOX` 那次事故就是「代码里用了、但从来没人定义」——
py_compile 不报错（NameError 是运行时的），单元测试又跑不到那条分支，
结果就是运行起来整帧推理失败、自瞄完全不动，而日志只有一行
`YOLO 推理失败: name '_PREVIEW_BOX' is not defined`。

用法：
    python Tools/check_undefined.py [文件]

退出码 0 = 通过，1 = 有未定义名字（会连同函数名、行号一起打印）。
"""
import ast
import builtins
import sys


def module_level_names(tree):
    """模块顶层真正定义过的名字（函数/类/赋值/import/循环变量/with/except）。"""
    top = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            top.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Name):
                        top.add(sub.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            top.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                top.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.For, ast.With, ast.Try, ast.If, ast.While)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    top.add(sub.id)
    return top


def local_names(fn):
    """函数体里所有「定义过」的名字：参数、嵌套函数参数、赋值、import、with/except。"""
    loc = set()
    for sub in ast.walk(fn):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = sub.args
            for x in (list(a.args) + list(a.kwonlyargs) + list(a.posonlyargs)):
                loc.add(x.arg)
            if a.vararg:
                loc.add(a.vararg.arg)
            if a.kwarg:
                loc.add(a.kwarg.arg)
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                loc.add(sub.name)
                loc.add("self")      # 方法体里 self 由绑定提供
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            loc.add(sub.id)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            for x in sub.names:
                loc.add((x.asname or x.name).split(".")[0])
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            loc.add(sub.name)
        elif isinstance(sub, ast.withitem) and sub.optional_vars is not None:
            for x in ast.walk(sub.optional_vars):
                if isinstance(x, ast.Name):
                    loc.add(x.id)
        elif isinstance(sub, ast.comprehension):
            for x in ast.walk(sub.target):
                if isinstance(x, ast.Name):
                    loc.add(x.id)
        elif isinstance(sub, ast.ClassDef):
            loc.add(sub.name)
    return loc


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "RookieAI.py"
    with open(path, encoding="utf-8-sig") as fh:
        tree = ast.parse(fh.read(), path)

    top = module_level_names(tree)
    builtin_names = set(dir(builtins))
    bad = []

    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        loc = local_names(node)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                name = sub.id
                if name in loc or name in top or name in builtin_names:
                    continue
                bad.append((node.name, name, sub.lineno))

    if bad:
        print(f"[FAIL] {path} 里有未定义的名字：")
        for fn, name, lineno in bad:
            print(f"  {fn}() 用到 {name}   L{lineno}")
        return 1

    print(f"[OK] {path}: 所有函数引用的全局名都存在")
    return 0


if __name__ == "__main__":
    sys.exit(main())
