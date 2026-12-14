from django.utils.translation import gettext_lazy as _

UI_COPY = {
    'band': {
        'low': _('Low'),
        'watch': _('Watch'),
        'elevated': _('Elevated'),
        'high': _('High'),
    },
    'chart': {
        'view_as_table': _('View as table'),
        'hide_table': _('Hide table'),
        'table_caption': _('Chart data'),
    },
    'table': {
        'caption': _('Data table'),
        'sort': _('Sort by %(label)s'),
        'previous': _('Previous page'),
        'next': _('Next page'),
    },
    'pagination': {'label': _('Table pages')},
    'drawer': {'close': _('Close panel')},
    'empty': {
        'title': _('Nothing to show yet'),
        'body': _('When there is something to review, it will appear here.'),
    },
    'loading': {'label': _('Loading content')},
    'error': {
        'title': _('This section could not be loaded'),
        'body': _('Please try again. If the problem continues, contact your support team.'),
    },
    'confirm': {'close': _('Cancel'), 'accept': _('Continue')},
    'student': {
        'request_chat': _('Request a chat with my mentor'),
        'request_chat_help': _('You can ask for a supportive conversation whenever one would help.'),
        'history': _('My history'),
        'history_help': _('A record of how your support indicators have changed over time.'),
    },
    'shell': {
        'open_command_palette': _('Open command palette'),
        'collapse_sidebar': _('Collapse sidebar'),
        'expand_sidebar': _('Expand sidebar'),
        'command_palette_title': _('Search pages and students'),
        'command_palette_pages_only_title': _('Search pages and actions'),
        'command_palette_hint': _('Type to search. Use the arrow keys to move and Enter to open.'),
        'command_palette_input': _('Search pages, students, and actions'),
        'command_palette_pages_only_input': _('Search pages and actions'),
        'command_palette_pages': _('Pages and actions'),
        'command_palette_students': _('Students'),
        'command_palette_empty': _('No matching pages or students.'),
        'command_palette_pages_only_empty': _('No matching pages or actions.'),
        'shortcuts_title': _('Keyboard shortcuts'),
        'shortcuts_help': _('Keyboard shortcut help'),
        'open_shortcuts': _('Show keyboard shortcuts'),
        'shortcut_palette': _('Open the command palette'),
        'shortcut_inbox': _('Go to your inbox'),
        'shortcut_search': _('Focus student search'),
        'shortcut_move': _('Move through a list'),
        'notifications': _('Notifications'),
        'notifications_unread': _('unread'),
        'notifications_all_caught_up': _('You’re all caught up.'),
        'notification_mark_read': _('Mark as read'),
        'notification_open_inbox': _('Open notification inbox'),
        'notification_load_error': _('Notifications could not be loaded. Please try again.'),
    },
}


def ui_copy():
    return UI_COPY
