# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Start the Gateway with Swarm workspace and system package preparation."""

import os


def main() -> None:
    # Resolve the instance before either workspace paths or Gateway config are loaded.
    from agent_gateway.dotenv_early import parse_dotenv_early

    parse_dotenv_early()

    from jiuwenswarm.common.utils import prepare_local_gateway_config

    env = os.environ.copy()
    prepare_local_gateway_config(env)
    os.environ.update(env)

    from agent_gateway.app_gateway import main as gateway_main
    from jiuwenswarm.extensions_v2.installation import prepare_for_launch

    prepare_for_launch()
    # Director / Game Mode methods are not in the protocol package: register them and
    # add them to the Gateway's forward lists, as jiuwenswarm.server.gateway_entry does.
    import jiuwenswarm.common.schema.message  # noqa: F401 - registers DIRECTOR_* / GAME_* members
    from jiuwenswarm.server.runtime.director.gateway_forwarding import install

    install()
    gateway_main()


if __name__ == "__main__":
    main()
