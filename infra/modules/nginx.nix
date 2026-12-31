{ config, lib, ... }:

let
  cfg = config.services.tornium-nginx;

  statusConfig = {
    services.nginx.virtualHosts."nginx-status" = {
      listen = [ { addr = "127.0.0.1"; port = 8080; } ];

      locations."/status" = {
        extraConfig = ''
          stub_status;

          allow 127.0.0.1;
          deny all;
        '';
      };
    };
  };
in {
  options.services.tornium-nginx = {
    enable-status = lib.mkEnableOption "NGINX Prometheus exporter";
  };

  config = lib.mkMerge [
    {
      services.nginx = {
        enable = true;
        recommendedProxySettings = false;
        recommendedTlsSettings = true;
        recommendedGzipSettings = true;
      };
    }

    (lib.mkIf cfg.enable-status statusConfig)
  ];

}
