{ config, pkgs, lib, ... }:

let
  cfg = config.services.tornium-web;
  cloudflare = import ./cloudflare.nix { inherit lib; };
  tornium_oc_graph = import ./tornium-oc-graph.nix { inherit pkgs; };

  prometheusMultiprocDir = "tornium-web-prometheus";

  tornium_commons_pkg = pkgs.callPackage ../../commons/package.nix {
    python3Packages = pkgs.python313Packages;
    tornium_oc_graph = tornium_oc_graph.tornium_oc_graph_pkg;
    src = ../../commons;
  };

  tornium_celery_pkg = pkgs.callPackage ../../celery/package.nix {
    python3Packages = pkgs.python313Packages;
    tornium_commons = tornium_commons_pkg;
    src = ../../celery;
  };

  tornium_application = pkgs.callPackage ../../application/package.nix {
    python3 = pkgs.python313;
    python3Packages = pkgs.python313Packages;
    python-liquid = pkgs.callPackage ../../application/python-liquid.nix { python3Packages = pkgs.python313Packages; };
    tornium_commons = tornium_commons_pkg;
    tornium_celery = tornium_celery_pkg;
    src = ../../application;
  };
in {
  options.services.tornium-web = {
    enable = lib.mkEnableOption "Tornium web service";

    port = lib.mkOption {
      type = lib.types.port;
      default = 5000;
      description = "Port for the web service to listen on.";
    };

    hostname = lib.mkOption {
      type = lib.types.str;
      description = "Bare hostname without scheme (e.g. tornium.com).";
    };

    torn_api_uri = lib.mkOption {
      type = lib.types.str;
      description = "Torn API URL to make API calls against.";
      default = "https://api.torn.com";
    };

    gunicornSocket = lib.mkOption {
      type = lib.types.str;
      description = "The path to the UNIX socket used for Gunicorn";
      default = "/run/tornium-web/gunicorn.sock";
    };
  };

  config = lib.mkIf cfg.enable {
    users.users.tornium-web = {
      isSystemUser = true;
      group = "tornium";
    };

    # These are declared here instead of in ../common as the nginx user only exists on hosts running nginx.
    sops.secrets."nginx/cloudflare_origin_cert" = { owner = "nginx"; };
    sops.secrets."nginx/cloudflare_origin_key" = { owner = "nginx"; };

    sops.templates."tornium-settings.json" = {
      content = ''
      {
        "bot_token": "${config.sops.placeholder."tornium/discord/bot_token"}",
        "bot_application_id": ${config.sops.placeholder."tornium/discord/bot_application_id"},
        "bot_application_public": "${config.sops.placeholder."tornium/discord/bot_application_public"}",
        "bot_client_secret": "${config.sops.placeholder."tornium/discord/bot_client_secret"}",
        "flask_secret": "${config.sops.placeholder."tornium/flask/secret"}",
        "flask_domain": "${cfg.hostname}",
        "flask_admin_passphrase": "${config.sops.placeholder."tornium/flask/admin_passphrase"}",
        "db_dsn": "postgresql://Tornium:${config.sops.placeholder."postgres/password"}@127.0.0.1:5432/Tornium",
        "redis_dsn": "redis://:${config.sops.placeholder."redis/password"}@127.0.0.1",
        "admin_passphrase": "${config.sops.placeholder."tornium/flask/admin_passphrase"}",
        "torn_api_uri": "${cfg.torn_api_uri}",
        "admin_users": [2383326],
        "banned_users": {
          "2353116": "ToS violation: potential scraping of Tornium"
        }
      }
      '';
      owner = "tornium";
      group = "tornium";
      mode = "0440";
    };

    systemd.services.tornium-web = {
      description = "Tornium Flask application";
      after = [ "network-online.target" "postgresql.service" "tornium-celery.service" ];
      wants = [ "network-online.target" ];
      restartTriggers = [ config.sops.templates."tornium-settings.json".path ];

      serviceConfig = {
        Type = "simple";
        User = "tornium-web";
        Group = "tornium";

        Environment = [
          "RESULT_BACKEND_CELERY=file"
          "RESULT_FILE_CELERY=/run/tornium-celery"
          "PROMETHEUS_MULTIPROC_DIR=/run/${prometheusMultiprocDir}"
          "TORNIUM_SETTINGS_FILE=${config.sops.templates."tornium-settings.json".path}"
          "PYTHONPATH=${tornium_application.srcDir}/${pkgs.python313.sitePackages}"
        ];

        WorkingDirectory = "${tornium_application.srcDir}";
        RuntimeDirectory = [ prometheusMultiprocDir ];
        RuntimeDirectoryMode = "0775";

        Restart = "on-failure";
        RestartSec = "2s";

        ExecStart = "${tornium_application.gunicornCmd} --worker-class gthread --workers 8 --threads 8 --capture-output --bind unix:${cfg.gunicornSocket} ${tornium_application.wsgi}";

        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        LockPersonality = true;
        RestrictSUIDSGID = true;

        ReadWritePaths = [ "/run/tornium-celery" ];
      };
    };

    systemd.sockets.tornium-web = {
      description = "UNIX socket for tornium-web.service";
      partOf = [ "tornium-web.service" ];
      wantedBy = [ "sockets.target" ];

      listenStreams = [ cfg.gunicornSocket ];

      socketConfig = {
        DirectoryMode = "0755";
        SocketUser = "tornium-web";
        SocketGroup = "nginx";
        SocketMode = "0660";
      };
    };

    services.nginx.virtualHosts."tornium-web" = {
      serverName = "tornium.com www.tornium.com";
      onlySSL = true;
      listen = [
        {
          addr = "0.0.0.0";
          port = 443;
          ssl = true;
        }
        {
          addr = "[::]";
          port = 443;
          ssl = true;
        }
      ];

      sslCertificate = config.sops.secrets."nginx/cloudflare_origin_cert".path;
      sslCertificateKey = config.sops.secrets."nginx/cloudflare_origin_key".path;

      locations."^~ /metrics" = {
        proxyPass = "http://unix:${cfg.gunicornSocket}";

        # We want to block requests to the metrics endpoint from external sources to avoid
        # potentially leaking data.
        extraConfig = ''
          allow 127.0.0.1;
          allow ::1;
          allow 10.0.0.0/8;
          deny all;
        '';
      };

      locations."/" = {
        proxyPass = "http://unix:${cfg.gunicornSocket}";
        recommendedProxySettings = false;

        extraConfig = ''
          keepalive_timeout 30;

          proxy_buffering off;
          proxy_request_buffering off;
          proxy_ignore_client_abort on;
          proxy_set_header Host $host;
          proxy_set_header X-Real-IP $remote_addr;
          proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
          proxy_set_header X-Forwarded-Proto $scheme;

          ${cloudflare.nginxRealIpRules}
        '';
      };

      extraConfig = ''
        charset utf-8;
      '';
    };

    networking.firewall.allowedTCPPorts = lib.mkAfter [ 443 ];
    networking.firewall.extraCommands = lib.mkAfter cloudflare.firewallRules;

    services.prometheus.scrapeConfigs = lib.mkAfter [
      {
        job_name = "Tornium Web Exporter";
        static_configs = [
          { targets = [ "localhost" ]; }
        ];
        relabel_configs = [{
          # We need to replace localhost with the UNIX socket for the gunicorn process to get
          # Prometheus to scrape the correct location. See
          #  - https://github.com/prometheus/prometheus/pull/18091
          #  - https://prometheus.io/docs/prometheus/latest/configuration/configuration/#relabel_config
          target_label = "__unix_socket__";
          replacement = cfg.gunicornSocket;
        }];
        scrape_interval = "5s";
      }
    ];

    environment.systemPackages = lib.mkAfter [
      (pkgs.writeShellScriptBin "tornium-gunicornc" ''
        set -euo pipefail

        export RESULT_BACKEND_CELERY=file
        export RESULT_FILE_CELERY=/run/tornium-celery
        export TORNIUM_SETTINGS_FILE="${config.sops.templates."tornium-settings.json".path}"
        export PYTHONPATH="${tornium_application.srcDir}/${pkgs.python313.sitePackages}"

        cd "${tornium_application.srcDir}"
        exec ${tornium_application.gunicornCmd} "$@"
      '')

      (pkgs.writeShellScriptBin "tornium-web" ''
        set -euo pipefail

        export RESULT_BACKEND_CELERY=file
        export RESULT_FILE_CELERY=/run/tornium-celery
        export TORNIUM_SETTINGS_FILE="${config.sops.templates."tornium-settings.json".path}"
        export PYTHONPATH="${tornium_application.srcDir}/${pkgs.python313.sitePackages}"

        cd "${tornium_application.srcDir}"
        exec ${tornium_application.pythonEnv}/bin/flask "$@"
      '')
    ];
  };
}
