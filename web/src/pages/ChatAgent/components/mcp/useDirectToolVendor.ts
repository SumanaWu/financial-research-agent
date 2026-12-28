import { useTranslation } from 'react-i18next';
import { useBrokerages } from '@/hooks/useMcpServers';

/** The project's own simulated account, which the ledger keeps as a vendor. */
export const SIMULATED_VENDOR = 'simulated';

export interface DirectToolVendor {
  name: string;
  label: string;
}

/**
 * The vendor behind a direct MCP tool's `<server>` segment, when it is one of
 * the brokerages this build ships. The server row is named after the vendor,
 * so the name is the lookup; anything else is a plain connector.
 */
export function useDirectToolVendor(server: string): DirectToolVendor | null {
  const { data } = useBrokerages();
  if (!server || !data) return null;
  const key = server.toLowerCase();
  const vendor = data.find((b) => b.name.toLowerCase() === key);
  return vendor ? { name: vendor.name, label: vendor.label } : null;
}

/** The vendor's label when known, else the server name as written. */
export function useDirectToolVendorLabel(server: string): string {
  const { t } = useTranslation();
  const vendor = useDirectToolVendor(server);
  return server === SIMULATED_VENDOR ? t('simAccount.title') : vendor?.label || server;
}
