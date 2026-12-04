import { api } from "./api";
import { useApi } from "./useApi";

/** The active candidate profile (first active one), or null when none exists. */
export function useActiveProfile() {
  const state = useApi((s) => api.profiles(s), []);
  const profile = state.data?.find((p) => p.is_active) ?? null;
  return { ...state, profile };
}
