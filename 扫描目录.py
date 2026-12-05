import os


def generate_tree(start_path, prefix="", output_lines=None):
    """
    递归生成文件夹的树状结构
    """
    if output_lines is None:
        output_lines = []

    # 获取当前目录下的所有文件和文件夹，并按名称排序
    entries = sorted(os.listdir(start_path))

    # 过滤掉隐藏文件（如 .git, __pycache__ 等），如果需要保留可以去掉这行
    entries = [e for e in entries if not e.startswith(".")]

    # 统计非隐藏文件的数量，用于判断是否是最后一个元素
    count = len(entries)

    for index, entry in enumerate(entries):
        # 判断是否是当前层级的最后一个元素
        connector = "└── " if index == count - 1 else "├── "
        full_path = os.path.join(start_path, entry)

        # print(f"DEBUG: prefix='{prefix}', connector='{connector}'")
        # 将当前节点加入结果列表
        output_lines.append(f"{prefix}{connector}{entry}")

        # 如果是文件夹，则递归处理
        if os.path.isdir(full_path):
            # 根据是否是最后一个元素，决定下一层的前缀是空格还是竖线
            extension = "    " if index == count - 1 else "│   "
            generate_tree(full_path, prefix + extension, output_lines)

    return output_lines


if __name__ == "__main__":
    # 获取当前脚本所在的绝对路径
    target_dir = os.path.dirname(os.path.abspath(__file__))

    # 获取文件夹名称作为根节点
    root_name = os.path.basename(target_dir)

    print(f"正在扫描目录: {target_dir}\n")

    # 生成结构图
    tree_lines = generate_tree(target_dir)

    # 打印结果（加上根节点）
    print(root_name)
    for line in tree_lines:
        print(line)

    # 如果需要保存到文件，可以取消下面的注释：
    with open("directory_structure.txt", "w", encoding="utf-8") as f:
        f.write(root_name + "\n")
        f.write("\n".join(tree_lines))
