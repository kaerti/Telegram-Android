#!/usr/bin/env python3
# 「加入会话分组」横幅功能的 CI 构建期源码注入。
#
# 用法: python3 patch-folder-popup.py [仓库根目录，默认当前目录]
#
# 设计: 仓库源码与上游保持一致，补丁只在 CI 构建机上临时打入，
# 这样 Sync fork 永远不冲突。每个锚点都断言唯一命中，锚点失效
# （上游改了这块代码）时脚本以非零码退出让构建失败，绝不静默跳过，
# 避免发出一个悄悄丢了功能的包。
#
# 功能语义与 smali 版一致（12.10.0 实测、13.4.6 已交付）：
# JoinGroupAlert.openChat 给 Bundle 加 just_created_chat=true；
# ChatActivity 在 chat_id 路径读到标记、或频道底部加入按钮点击后，
# 弹「加入会话分组 / 去选择」横幅，点选打开 FiltersListBottomSheet
# 写入分组并同步服务器。
import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else '.'
UI = os.path.join(ROOT, 'TMessagesProj/src/main/java/org/telegram/ui')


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


# ---------- 1. JoinGroupAlert.openChat: 加 just_created_chat 标记 ----------
path = os.path.join(UI, 'Components/JoinGroupAlert.java')
s = read(path)
assert_absent(s, 'just_created_chat', 'JoinGroupAlert')
s = replace_once(
    s,
    '        args.putLong("chat_id", chatId);\n',
    '        args.putLong("chat_id", chatId);\n'
    '        args.putBoolean("just_created_chat", true); // [folder-popup]\n',
    'JoinGroupAlert.openChat')
write(path, s)
print('patched JoinGroupAlert.java')

# ---------- 2. FiltersListBottomSheet: 构造参数 DialogsActivity -> BaseFragment ----------
# 原构造只用 getParentActivity()/getMessagesController()，都是 BaseFragment 的方法，
# 放宽后 ChatActivity 也能打开分组选择；原调用方传 DialogsActivity 仍然兼容。
path = os.path.join(UI, 'Components/FiltersListBottomSheet.java')
s = read(path)
s = replace_once(s, 'import org.telegram.ui.DialogsActivity;\n', '', 'FiltersListBottomSheet import')
s = replace_once(
    s,
    '    private final DialogsActivity fragment;\n',
    '    private final BaseFragment fragment; // [folder-popup] 放宽类型\n',
    'FiltersListBottomSheet field')
s = replace_once(
    s,
    '    public FiltersListBottomSheet(DialogsActivity baseFragment, ArrayList<Long> selectedDialogs) {\n',
    '    public FiltersListBottomSheet(BaseFragment baseFragment, ArrayList<Long> selectedDialogs) { // [folder-popup] 放宽类型\n',
    'FiltersListBottomSheet ctor')
if 'DialogsActivity' in s:
    raise SystemExit('补丁失败 [FiltersListBottomSheet]: 仍有 DialogsActivity 引用未处理')
write(path, s)
print('patched FiltersListBottomSheet.java')

# ---------- 3. ChatActivity: 字段 + 两个触发点 + 新增方法 ----------
path = os.path.join(UI, 'ChatActivity.java')
s = read(path)
assert_absent(s, 'selectedDialogsFolderPopup', 'ChatActivity field')
assert_absent(s, 'goSelectChatGroup', 'ChatActivity methods')

s = replace_once(
    s,
    '    private long dialog_id;\n',
    '    private long dialog_id;\n'
    '    private ArrayList<Long> selectedDialogsFolderPopup; // [folder-popup]\n',
    'ChatActivity field')

# 触发点 A: onFragmentCreate 的 chat_id 路径，dialog_id 赋值后
s = replace_once(
    s,
    '            dialog_id = -chatId;\n',
    '            dialog_id = -chatId;\n'
    '            folderPopupIfJustCreated(); // [folder-popup]\n',
    'ChatActivity onFragmentCreate trigger')

# 触发点 B: 频道底部加入按钮（非 join_request 路径）的 addUserToChat 调用后。
# join_request 路径的 addUserToChat 写法不同，不会命中此锚点，与 Turrit 行为一致。
s = replace_once(
    s,
    '                                    }, null, null, addToNews);\n'
    '                            NotificationCenter.getGlobalInstance().postNotificationName(NotificationCenter.closeSearchByActiveAction);\n',
    '                                    }, null, null, addToNews);\n'
    '                            goSelectChatGroup(); // [folder-popup]\n'
    '                            NotificationCenter.getGlobalInstance().postNotificationName(NotificationCenter.closeSearchByActiveAction);\n',
    'ChatActivity bottom join trigger')

# 新增方法插在 onFragmentCreate 之前
methods = '''    // [folder-popup] 加入群组后弹「加入会话分组」横幅，CI 构建期注入，逻辑与 smali 版一致
    private void folderPopupIfJustCreated() {
        if (justCreatedChat) {
            goSelectChatGroup();
        }
    }

    private void goSelectChatGroup() {
        if (selectedDialogsFolderPopup == null) {
            selectedDialogsFolderPopup = new ArrayList<>();
        }
        selectedDialogsFolderPopup.clear();
        selectedDialogsFolderPopup.add(dialog_id);
        AndroidUtilities.runOnUIThread(() -> {
            BulletinFactory factory = BulletinFactory.global();
            if (factory == null) {
                return;
            }
            Bulletin bulletin = factory.createSimpleBulletin(0, "加入会话分组", "去选择", 5000, this::folderPopupOpenFilters);
            if (bulletin != null) {
                bulletin.hideAfterBottomSheet(false).setDuration(5000).show();
            }
        });
    }

    public void folderPopupOpenFilters() {
        FiltersListBottomSheet sheet = new FiltersListBottomSheet(this, selectedDialogsFolderPopup);
        sheet.setDelegate(this::folderPopupDidSelectFilter);
        showDialog(sheet);
    }

    public void folderPopupDidSelectFilter(MessagesController.DialogFilter dialogFilter, boolean checked) {
        ArrayList<Long> dialogsCount = FiltersListBottomSheet.getDialogsCount(this, dialogFilter, selectedDialogsFolderPopup, true, false);
        if (!checked) {
            int size = (dialogFilter != null ? dialogFilter.alwaysShow.size() : 0) + dialogsCount.size();
            if ((size > getMessagesController().config.dialogFiltersChatsLimitDefault.get() && !getUserConfig().isPremium())
                    || size > getMessagesController().config.dialogFiltersChatsLimitPremium.get()) {
                showDialog(new LimitReachedBottomSheet(this, getContext(), LimitReachedBottomSheet.TYPE_CHATS_IN_FOLDER, currentAccount, null));
                return;
            }
        }
        if (dialogFilter != null) {
            if (checked) {
                for (int i = 0; i < selectedDialogsFolderPopup.size(); i++) {
                    dialogFilter.neverShow.add(selectedDialogsFolderPopup.get(i));
                    dialogFilter.alwaysShow.remove(selectedDialogsFolderPopup.get(i));
                }
                FilterCreateActivity.saveFilterToServer(dialogFilter, dialogFilter.flags, dialogFilter.name, dialogFilter.entities, dialogFilter.title_noanimate, dialogFilter.color, dialogFilter.alwaysShow, dialogFilter.neverShow, dialogFilter.pinnedDialogs, false, false, true, true, false, this, null);
                long dialogId = selectedDialogsFolderPopup.size() == 1 ? selectedDialogsFolderPopup.get(0) : 0L;
                UndoView undoView = getUndoView();
                if (undoView != null) {
                    undoView.showWithAction(dialogId, 21, selectedDialogsFolderPopup.size(), dialogFilter, null, null);
                }
            } else {
                if (!dialogsCount.isEmpty()) {
                    for (int i = 0; i < dialogsCount.size(); i++) {
                        dialogFilter.neverShow.remove(dialogsCount.get(i));
                    }
                    dialogFilter.alwaysShow.addAll(dialogsCount);
                    FilterCreateActivity.saveFilterToServer(dialogFilter, dialogFilter.flags, dialogFilter.name, dialogFilter.entities, dialogFilter.title_noanimate, dialogFilter.color, dialogFilter.alwaysShow, dialogFilter.neverShow, dialogFilter.pinnedDialogs, false, false, true, true, false, this, null);
                }
                long dialogId = dialogsCount.size() == 1 ? dialogsCount.get(0) : 0L;
                UndoView undoView = getUndoView();
                if (undoView != null) {
                    undoView.showWithAction(dialogId, 20, dialogsCount.size(), dialogFilter, null, null);
                }
            }
        } else {
            presentFragment(new FilterCreateActivity(null, dialogsCount));
        }
        hideActionMode();
    }

'''
s = replace_once(
    s,
    '    @Override\n    public boolean onFragmentCreate() {\n',
    methods + '    @Override\n    public boolean onFragmentCreate() {\n',
    'ChatActivity new methods')
write(path, s)
print('patched ChatActivity.java')
print('ALL PATCHES OK')
