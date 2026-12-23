"use client";

import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { Role, Session } from "@/lib/types";

// Tells the middleware that someone is signed in. It holds no token
const cookie = (seconds: number) => {
  document.cookie = `harmoni_token=1; path=/; max-age=${seconds}; SameSite=Strict`;
};

interface AuthState {
  role: Role;
  token: string | null;
  tenantSlug: string | null;
  isAuthenticated: boolean;
  isDemo: boolean;
  login: (session: Session) => void;
  enterDemo: () => void;
  logout: () => void;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      tenantSlug: null,
      role: "viewer",
      isAuthenticated: false,
      isDemo: false,

      login: ({ access_token, expires_in, tenant_slug, role }) => {
        cookie(expires_in);
        set({ token: access_token, tenantSlug: tenant_slug, role, isAuthenticated: true, isDemo: false });
      },

      enterDemo: () => {
        cookie(86_400);
        set({ token: "demo", tenantSlug: "demo", role: "admin", isAuthenticated: true, isDemo: true });
      },

      logout: () => {
        cookie(0);
        set({ token: null, tenantSlug: null, role: "viewer", isAuthenticated: false, isDemo: false });
      },
    }),
    {
      name: "harmoni-auth",
      partialize: (state) => ({
        token: state.token,
        tenantSlug: state.tenantSlug,
        role: state.role,
        isAuthenticated: state.isAuthenticated,
        isDemo: state.isDemo,
      }),
    }
  )
);
