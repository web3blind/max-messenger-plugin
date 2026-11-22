"""Native registration without active dependency provisioning."""
import importlib.util
from importlib.metadata import version, PackageNotFoundError
from .targets import parse_project_ref, validate_project_target

def check_requirements():
    for package,floor,ceiling in [('httpx',(0,28),(1,0)),('aiohttp',(3,12),(4,0))]:
        try:
            actual=tuple(int(p) for p in version(package).split('.')[:2])
        except (PackageNotFoundError,ValueError):return False
        if not floor<=actual<ceiling:return False
    return True

def factory(config):
    from .adapter import MaxAdapter
    return MaxAdapter(config)

def validate_config(config):
    from .config import Settings
    try:
        settings=Settings.from_platform(config)
        return bool(settings.token)
    except (ValueError,TypeError,AttributeError):return False

def target_syntax(ref):
    from gateway.platforms.send_targets import NOT_EXPLICIT
    return parse_project_ref(ref) or NOT_EXPLICIT

def standalone(*args,**kwargs):
    from .standalone import send_standalone
    return send_standalone(*args,**kwargs)

def setup():
    print('MAX: configure platforms.max.extra in config.yaml. Store MAX_BOT_TOKEN only in the active profile secret store. See docs/CONFIGURATION.md and docs/IDS.md. No connection is made by setup.')

def register(ctx):
    from .native_prompt_admission import NativePromptAdmission
    native_admissions = NativePromptAdmission()
    ctx.register_hook('pre_gateway_dispatch', native_admissions.pre_dispatch)
    ctx.on_unload(native_admissions.close)
    from .read_cli import setup_parser, dispatch
    ctx.register_cli_command(name='max-read', help='Read a bounded history page as the MAX bot',
                             setup_fn=setup_parser, handler_fn=dispatch,
                             description='Operator-only read access to chats visible to the configured MAX bot.')
    from .connectmax import ConnectMax
    connect = ConnectMax()
    from .initmax import InitMax
    initializer = InitMax()
    init_handle = ctx.register_command('initmax', initializer.command_fallback,
                                      description='Initialize MAX webhook from a verified private home.')
    initializer.bind(ctx, init_handle)
    ctx.register_hook('pre_gateway_dispatch', initializer.pre_dispatch)
    handle = ctx.register_command('connectmax', connect.command_fallback,
                         description='Connect a MAX personal chat, then selected user/group pairs.',
                         args_hint='[all | confirm REQUEST | cancel [REQUEST] | revoke]')
    ctx.register_hook('pre_gateway_dispatch', connect.pre_dispatch)
    from .connect_buttons import ConnectButtons
    connect.buttons = ConnectButtons(connect, ctx, handle)
    from gateway.platforms.send_targets import StandaloneSendPolicy
    ctx.register_platform('max','MAX',connect.factory,check_requirements,
        validate_config=validate_config,config_connected_fn=validate_config,is_connected=validate_config,
        required_env=['MAX_BOT_TOKEN'],install_hint='Requires httpx>=0.28,<1 and aiohttp>=3.12,<4 in the Hermes PM environment.',
        setup_fn=setup,max_message_length=0,allow_update_command=False,
        parse_target_ref_fn=parse_project_ref,validate_target_ref_fn=validate_project_target,target_ref_syntax_fn=target_syntax,
        standalone_sender_fn=standalone,standalone_send=StandaloneSendPolicy(label='MAX',all_sends=True,media=True,captionable=True,forward_force_document=True),
        platform_hint='MAX supports formatted text and bounded media. Targets must use user:<id> or chat:<id>. Virtual project lanes are not native MAX topics. Audio uses standard Hermes STT. Round-video UI is unverified.',
        display_tier='minimal',pii_safe=True)
