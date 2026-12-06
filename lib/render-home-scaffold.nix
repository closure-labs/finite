{
  pkgs,
  foundation,
  releaseInfo,
}:
foundation.lib.mkConsumerTemplate {inherit pkgs releaseInfo;}
