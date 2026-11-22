"""MAX menus use real message buttons, never manufacture command authority."""


def command_catalog():
    from hermes_cli.commands import COMMAND_REGISTRY, _is_gateway_available, _resolve_config_gates
    gates = _resolve_config_gates()
    items = [{'name': c.name, 'description': c.describe()[:128]}
              for c in COMMAND_REGISTRY if c.name != 'commands' and _is_gateway_available(c, gates)]
    items += [{'name': 'id', 'description': 'Ваш MAX ID и ID чата'},
              {'name': 'projects', 'description': 'Проекты MAX'}]
    return list({item['name']: item for item in items}.values())


async def register_commands(client):
    commands = command_catalog()[:32]
    await client.request('PATCH', '/me/commands', json={'commands': commands})
    actual = (await client.request('GET', '/me')).get('commands', [])
    if actual != commands:
        raise ValueError('MAX command registration readback mismatch')
    return commands

