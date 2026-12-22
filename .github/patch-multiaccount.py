#!/usr/bin/env python3
# 「10 个账号登录」的 CI 构建期源码注入（原理见 turrit-multiaccount 逆向报告）。
#
# 用法: python3 patch-multiaccount.py [仓库根目录，默认当前目录]
#
# 设计: 仓库源码与上游保持一致，补丁只在 CI 构建机上临时打入，
# 这样 Sync fork 永远不冲突。每个锚点都断言唯一命中，锚点失效
# （上游改了这块代码）时脚本以非零码退出让构建失败，绝不静默跳过。
#
# 官方多账号是槽位数组架构：UserConfig.MAX_ACCOUNT_COUNT 决定槽位数，
# 29 个按账号分的单例数组、存储目录（files/accountN/）、通知 id/组/channel
# 后缀、推送 other_uids 遍历全部以它为界。改常量 4->10 全量重编即扩容，
# 第 4-10 个账号与前几个走同一套路径（Turrit 即如此实现）。
# 另外删掉三个添加入口的 Premium 预留判断（无 Premium 时扣掉
# MAX-DEFAULT 个空槽并弹 LimitReachedBottomSheet），使 10 个槽位全部免费可用；
# 资料页的 Premium 宣传文案行一并去掉，getMaxAccountCount() 改为返回 10，
# 避免文案数字与实际不一致。设置搜索里的添加入口（ProfileActivity）
# 本来就没有 Premium 检查，扩容后自动可用，无需改动。
import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else '.'
JAVA = os.path.join(ROOT, 'TMessagesProj/src/main/java/org/telegram')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def replace_once(text, old, new, label):
    n = text.count(old)
    if n != 1:
        raise SystemExit(f'补丁失败 [{label}]: 锚点命中 {n} 次（应为 1），上游可能已改动这块代码')
    return text.replace(old, new)


def assert_absent(text, marker, label):
    if marker in text:
        raise SystemExit(f'补丁失败 [{label}]: 已存在标记 {marker!r}，疑似重复打补丁')


# ---------- 1. UserConfig: 槽位数 4 -> 10，文案函数返回 10 ----------
path = os.path.join(JAVA, 'messenger/UserConfig.java')
s = read(path)
assert_absent(s, '[multiaccount]', 'UserConfig')
s = replace_once(
    s,
    '    public final static int MAX_ACCOUNT_DEFAULT_COUNT = 3;\n'
    '    public final static int MAX_ACCOUNT_COUNT = 4;\n',
    '    public final static int MAX_ACCOUNT_DEFAULT_COUNT = 10; // [multiaccount] 与槽位数一致，不预留 Premium 槽位\n'
    '    public final static int MAX_ACCOUNT_COUNT = 10; // [multiaccount] 官方为 4，扩到 10 个账号\n',
    'UserConfig constants')
s = replace_once(
    s,
    '    public static int getMaxAccountCount() {\n'
    '        return hasPremiumOnAccounts() ? 5 : 3;\n'
    '    }\n',
    '    public static int getMaxAccountCount() {\n'
    '        return MAX_ACCOUNT_COUNT; // [multiaccount] 文案数字与实际槽位数一致\n'
    '    }\n',
    'UserConfig getMaxAccountCount')
write(path, s)
print('patched UserConfig.java')

# ---------- 2. 三个添加入口: 删 Premium 预留判断 ----------
# MainTabsActivity（底栏头像长按账号选择器）与 LogoutActivity 缩进相同，
# 区别只在弹 LimitReachedBottomSheet 的写法；UserInfoActivity（资料页）缩进少一级。
ENTRANCES = [
    ('ui/MainTabsActivity.java', '                ', 'showDialog(new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null));'),
    ('ui/UserInfoActivity.java', '            ', 'showDialog(new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null));'),
    ('ui/LogoutActivity.java', '                ', None),  # 两行写法，单独拼
]
for rel, ind, sheet_line in ENTRANCES:
    path = os.path.join(JAVA, rel)
    s = read(path)
    assert_absent(s, '[multiaccount]', rel)
    if sheet_line is not None:
        sheet_block = f'{ind}    {sheet_line}\n'
    else:
        sheet_block = (
            f'{ind}    LimitReachedBottomSheet limitReachedBottomSheet = new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null);\n'
            f'{ind}    showDialog(limitReachedBottomSheet);\n'
        )
    old = (
        f'{ind}if (!UserConfig.hasPremiumOnAccounts()) {{\n'
        f'{ind}    freeAccounts -= (UserConfig.MAX_ACCOUNT_COUNT - UserConfig.MAX_ACCOUNT_DEFAULT_COUNT);\n'
        f'{ind}}}\n'
        f'{ind}if (freeAccounts > 0 && availableAccount != null) {{\n'
        f'{ind}    presentFragment(new LoginActivity(availableAccount));\n'
        f'{ind}}} else if (!UserConfig.hasPremiumOnAccounts()) {{\n'
        + sheet_block +
        f'{ind}}}\n'
    )
    new = (
        f'{ind}// [multiaccount] 10 个槽位全部免费可用，不做 Premium 预留\n'
        f'{ind}if (freeAccounts > 0 && availableAccount != null) {{\n'
        f'{ind}    presentFragment(new LoginActivity(availableAccount));\n'
        f'{ind}}}\n'
    )
    s = replace_once(s, old, new, f'{rel} add-account entrance')
    write(path, s)
    print(f'patched {rel}')

# ---------- 3. UserInfoActivity: 去掉「开通 Premium 加更多账号」宣传行 ----------
# 10 个槽位已免费，再显示 AddAccountInfo 宣传文案会误导；改为普通 shadow 分隔。
path = os.path.join(JAVA, 'ui/UserInfoActivity.java')
s = read(path)
s = replace_once(
    s,
    '            if (!UserConfig.hasPremiumOnAccounts()) {\n'
    '                final int moreAccounts = Math.max(0, UserConfig.getMaxAccountCount() - UserConfig.getActivatedAccountsCount());\n',
    '            if (false) { // [multiaccount] 10 个账号已免费，不再显示 Premium 加账号宣传\n'
    '                final int moreAccounts = Math.max(0, UserConfig.getMaxAccountCount() - UserConfig.getActivatedAccountsCount());\n',
    'UserInfoActivity premium promo')
write(path, s)
print('patched UserInfoActivity.java (promo)')
print('ALL PATCHES OK')
