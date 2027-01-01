import { useQuery } from '@tanstack/react-query';

import * as accountsApi from './api';
import type { DemoAccount, DemoChoice, User } from './types';

export const demoAccountsKey = ['auth', 'demo-accounts'] as const;

export interface Demo {
  enabled: boolean;
  accounts: DemoAccount[];
  /** Whether a visitor can create an account; ``undefined`` until the server has answered. */
  signupOpen: boolean | undefined;
  loading: boolean;
  /** What ``user`` entered the demo as; ``null`` for everybody who is not one of its accounts. */
  choiceOf: (user: Pick<User, 'email'> | null) => DemoChoice | null;
}

/**
 * The demo accounts the server offers (none unless it runs in demo mode).  A failure is not an
 * error to show: the login form works without them, so the list is simply empty.
 */
export function useDemoAccounts(): Demo {
  const query = useQuery({
    queryKey: demoAccountsKey,
    queryFn: accountsApi.demoAccounts,
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  const data = query.data;
  const accounts = data && data.enabled ? data.accounts : [];
  const visitors = data && data.visitor_domain ? `@${data.visitor_domain}` : null;
  return {
    enabled: accounts.length > 0,
    accounts,
    signupOpen: query.isPending ? undefined : !data || data.signup_open,
    loading: query.isPending,
    choiceOf: (user) => {
      if (!user) return null;
      if (visitors && user.email.endsWith(visitors)) return 'new-student';
      return accounts.find((account) => account.email === user.email)?.role ?? null;
    },
  };
}

export default useDemoAccounts;
