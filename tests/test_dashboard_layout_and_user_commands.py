from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_user_dashboard_button_rows_are_grouped_as_requested():
    source = (ROOT / "app" / "bot.py").read_text()
    start = source.index("async def _creator_home_keyboard(")
    end = source.index("\n\ndef _subscription_tier_label", start)
    keyboard = source[start:end]

    assert 'text="𝕏 Boost", callback_data="xboost:open"' in keyboard
    assert 'text="Gas", callback_data="gas:open"' in keyboard
    assert 'text="My Credits", callback_data="credits:open"' in keyboard
    assert 'text="My Plans", callback_data="user_plans:open"' in keyboard
    assert 'text="Earlier Access", callback_data="subscriber_access:open"' in keyboard
    assert 'elif has_active_subscription:' in keyboard
    assert 'text="Subscribe", callback_data="subscribe:open"' in keyboard

    revenue = keyboard.index('text="Revenue"')
    first_row = keyboard.index('text="𝕏 Boost"')
    gas = keyboard.index('text="Gas"')
    second_row = keyboard.index('text="My Credits"')
    plans = keyboard.index('text="My Plans"')
    assert revenue < first_row < gas < second_row < plans
    assert 'if is_super_admin:' in keyboard


def test_help_is_registered_and_sendvote_is_not_in_telegram_command_menu():
    main_source = (ROOT / "app" / "main.py").read_text()
    bot_source = (ROOT / "app" / "bot.py").read_text()
    command_start = main_source.index("async def _register_bot_commands_until_success")
    command_end = main_source.index("\n\nasync def ", command_start + 10)
    command_block = main_source[command_start:command_end]

    assert 'BotCommand(command="help"' in command_block
    assert 'BotCommand(command="sendvote"' not in command_block
    assert '@router.message(Command("help"))' in bot_source
    assert '@router.message(Command("sendvote"))' in (ROOT / "app" / "feature_vote.py").read_text()



def test_dashboard_uses_daily_free_label():
    source = (ROOT / "app" / "bot.py").read_text()
    start = source.index("async def _user_dashboard_text(")
    end = source.index("\n\n@router.callback_query", start)
    dashboard = source[start:end]

    assert '<b>Daily Free:</b>' in dashboard
    assert '<b>Daily allowance:</b>' not in dashboard

def test_x_comment_menu_shows_random_custom_orders_and_back():
    source = (ROOT / "app" / "bot.py").read_text()
    keyboard_start = source.index("def _x_comment_keyboard()")
    keyboard_end = source.index("\n\ndef _x_comment_quantity_keyboard", keyboard_start)
    keyboard = source[keyboard_start:keyboard_end]

    random_button = keyboard.index('text="Random", callback_data="xcomment:random"')
    custom_button = keyboard.index('text="Custom", callback_data="xcomment:custom"')
    orders_button = keyboard.index('text="My Orders", callback_data="xcomment:orders"')
    back_button = keyboard.index('text="← Back", callback_data="xboost:open"')
    assert random_button < custom_button < orders_button < back_button

    handler_start = source.index('@router.callback_query(F.data == "xboost:comment")')
    handler_end = source.index(chr(10) + chr(10) + "@router.callback_query", handler_start)
    handler = source[handler_start:handler_end]
    assert "What type of Comments do you want?" in handler
    assert "_x_comment_keyboard()" in handler
    assert "edit_text(" in handler

    assert 'text="With Noyra", callback_data="xcomment:method:noyra"' in source
    assert 'text="Write My Own", callback_data="xcomment:method:own"' in source
    assert 'text="Custom", callback_data=f"xcomment:custom_amount:{kind}"' in source
    assert 'text="← Back", callback_data="xboost:comment"' in source
    assert "async def x_comment_method_noyra" in source
    assert "async def x_comment_method_own" in source
    assert "generate_reply(" in source
    assert 'F.data.startswith("xcomment:quantity:")' in source
    assert 'F.data.startswith("xcomment:custom_amount:")' in source

    for callback in ("xcomment:random", "xcomment:custom", "xcomment:confirm", "xcomment:cancel"):
        assert f'F.data == "{callback}"' in source
    assert "async def _x_comment_capture_input" in source
    assert "await rss_client.add_comment_order(" in source


def test_rss_x_comment_service_lookup_is_available_in_super_admin_control():
    source = (ROOT / "app" / "bot.py").read_text()
    helper_start = source.index("def _rss_is_comment_service")
    helper_end = source.index("\n\ndef _rss_catalogue_diagnostic", helper_start)
    helper = source[helper_start:helper_end]
    assert "_rss_is_x_service(service)" in helper
    assert "comments?" in helper
    assert "replies?" in helper

    keyboard_start = source.index("def _rss_keyboard")
    keyboard_end = source.index('\n\n@router.callback_query(F.data == "rss:open")', keyboard_start)
    keyboard = source[keyboard_start:keyboard_end]
    assert 'text="X Comments Services", callback_data="rss:comments"' in keyboard

    handler_start = source.index('@router.callback_query(F.data == "rss:comments")')
    handler_end = source.index(chr(10) + chr(10) + "@router.callback_query", handler_start)
    handler = source[handler_start:handler_end]
    assert "_is_smm_super_admin(call.from_user.id)" in handler
    assert "rss_client.services()" in handler
    assert "_rss_is_comment_service(service)" in handler
    assert 'ID | Service | Rate | Min–Max' in handler
    assert 'service.get("service"' in handler
    assert 'format_rate(service.get("rate"))' in handler


def test_x_boost_buttons_use_requested_rows_and_keep_callbacks():
    source = (ROOT / "app" / "bot.py").read_text()
    keyboard_start = source.index("def _x_boost_keyboard()")
    keyboard_end = source.index(chr(10) + chr(10) + '@router.callback_query(F.data == "xboost:open")', keyboard_start)
    keyboard = source[keyboard_start:keyboard_end]

    likes = keyboard.index('text="𝕏 Likes", callback_data="xboost:likes"')
    comment = keyboard.index('text="𝕏 Comment", callback_data="xboost:comment"')
    views = keyboard.index('text="𝕏 Views", callback_data="xviews:open"')
    repost = keyboard.index('text="𝕏 Repost", callback_data="xboost:repost"')
    bookmarks = keyboard.index('text="𝕏 Bookmarks", callback_data="xboost:bookmarks"')
    back = keyboard.index('text="← Back", callback_data="user_dashboard:open"')
    assert likes < comment < views < repost < bookmarks < back
    assert 'text="𝕏 Premium"' not in keyboard
    assert 'callback_data="xboost:premium"' not in keyboard
    assert 'text="𝕏 Followers"' not in keyboard
    assert keyboard.count("callback_data=") == 6

    # The Premium feature handler remains intact; only its menu button is removed.
    handler_start = source.index('@router.callback_query(F.data == "xboost:premium")')
    handler_end = source.index(chr(10) + chr(10) + "@router.callback_query", handler_start)
    handler = source[handler_start:handler_end]
    assert "𝕏 Premium Subscription" in handler
    assert "Get your X Premium subscription for just $5." in handler
    assert "To get yours, contact </code>" in handler
    assert "https://t.me/Oaaketh" in handler
    assert "@Oaaketh</a><code>." in handler
    assert 'text="← X Boost", callback_data="xboost:open"' in handler
    assert 'text="My Dashboard", callback_data="user_dashboard:open"' in handler


def test_refunded_slow_x_views_orders_stay_terminal_in_history():
    source = (ROOT / "app" / "bot.py").read_text()
    start = source.index("async def _x_views_order_progress(")
    end = source.index("\n\nasync def _render_x_views_orders", start)
    progress = source[start:end]

    assert 'is_refunded = current_status == "refunded"' in progress
    assert "if not is_cancelled and not is_refunded:" in progress
    assert "is_completed = is_refunded or is_cancelled or (" in progress
    assert '"Refunded" if is_refunded' in progress



def test_x_repost_orders_require_manual_super_admin_owlet_placement():
    repost = (ROOT / "app" / "repost.py").read_text()
    bot = (ROOT / "app" / "bot.py").read_text()

    assert "REPOST_SERVICE_ID = 21586" in repost
    assert "REPOST_MIN = 25" in repost
    assert "REPOST_MAX = 1000" in repost
    assert 'provider: str = "the_owlet"' in repost
    assert "async def attach_manual_provider_ids" in repost
    assert "owlet_reference_id=$3" in repost
    assert "provider_order_id=$2" in repost
    assert 'callback_data=f"xrepost:place:{order_id}"' in bot
    assert "await x_repost.attach_manual_provider_ids(" in bot
    confirm = bot[bot.index('@router.callback_query(F.data == "xrepost:confirm")'):bot.index("async def _x_repost_capture_input")]
    assert "await the_owlet_client.add_order(" not in confirm
    assert "await rss_client.add_order(" in confirm
    assert "QUICK_REPOST_SERVICE_ID" in confirm
    assert '"manual_admin_order": True' in confirm
    assert "QUICK_REPOST_MIN = 50" in repost
    assert "QUICK_REPOST_MAX = 1500" in repost
    assert "await rss_client.add_order(" not in repost


def test_x_repost_worker_checks_api_order_and_reminds_admin_after_one_hour():
    repost = (ROOT / "app" / "repost.py").read_text()
    bot = (ROOT / "app" / "bot.py").read_text()

    assert "await the_owlet_client.order_status(provider_id)" in repost
    assert "admin_reminder_sent_at" in repost
    assert "NOW()-INTERVAL '1 hour'" in repost
    assert "xrepost:place:" in repost
    assert "async def _x_repost_admin_capture_input" in bot
    assert "API Order Number" in bot


def test_x_repost_quantity_limits_are_25_to_1000_everywhere():
    repost = (ROOT / "app" / "repost.py").read_text()
    bot = (ROOT / "app" / "bot.py").read_text()

    assert "REPOST_MIN = 25" in repost
    assert "REPOST_MAX = 1000" in repost
    assert "Minimum: {minimum:,} · Maximum: {maximum:,}" in bot
    assert "minimum <= int(raw) <= maximum" in bot
    assert "Quick Repost" in bot and "Slow Repost" in bot
    assert "QUICK_REPOST_MIN = 50" in repost
    assert "QUICK_REPOST_MAX = 1500" in repost
    assert 'text="25", callback_data="xrepost:quantity:25"' in bot
    assert 'text="50", callback_data="xrepost:quantity:50"' in bot
    assert 'text="100", callback_data="xrepost:quantity:100"' in bot
    assert 'text="200", callback_data="xrepost:quantity:200"' in bot
