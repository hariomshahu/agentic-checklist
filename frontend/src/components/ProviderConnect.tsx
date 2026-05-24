interface ProviderConnectProps {
  providerLabel: string;
  connected: boolean;
  loading: boolean;
  loginUrl: string;
  onDisconnect: () => void | Promise<void>;
  disabled?: boolean;
  disabledMessage?: string;
  hint?: string;
}

export function ProviderConnect({
  providerLabel,
  connected,
  loading,
  loginUrl,
  onDisconnect,
  disabled = false,
  disabledMessage,
  hint,
}: ProviderConnectProps) {
  const handleConnect = () => {
    window.location.href = loginUrl;
  };

  const statusText = loading
    ? `Checking ${providerLabel} connection...`
    : disabled
      ? `${providerLabel} not configured`
      : connected
        ? `${providerLabel} connected`
        : `${providerLabel} not connected`;

  return (
    <div
      className={`provider-connect ${
        connected && !disabled ? "is-connected" : "is-disconnected"
      } ${disabled ? "is-disabled" : ""}`}
    >
      <div className="provider-connect-row">
        <span className="dot" aria-hidden />
        <span className="status-text">{statusText}</span>
        {connected && !disabled ? (
          <button
            type="button"
            className="btn-secondary"
            onClick={() => void onDisconnect()}
            disabled={loading}
          >
            Disconnect
          </button>
        ) : (
          <button
            type="button"
            className="btn-primary btn-sm"
            onClick={handleConnect}
            disabled={loading || disabled}
          >
            Connect {providerLabel}
          </button>
        )}
      </div>
      {disabled && disabledMessage && (
        <p className="hint">{disabledMessage}</p>
      )}
      {!connected && !disabled && !loading && hint && (
        <p className="hint">{hint}</p>
      )}
    </div>
  );
}
