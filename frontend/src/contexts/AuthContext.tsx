import {
  createContext,
  useContext,
  useState,
  useEffect,
  ReactNode,
} from "react";
import { apiClient, API_BASE_URL, AUTH_EXPIRED_EVENT, setOnTokenRefresh, setSuppressAuthExpired } from "../lib/api";

interface User {
  id: string;
  email: string;
  display_name: string;
  roles: ("author" | "explorer" | "creator" | "superadmin")[];
  role?: "author" | "explorer" | "creator" | "superadmin";
  preferred_mode?: "explorer" | "creator";
  onboarding_completed: boolean;
  subscription_tier?: string; // User subscription tier (free, basic, standard, premium, professional, enterprise)
}

export const hasRole = (user: User | null, role: "author" | "explorer" | "creator" | "superadmin"): boolean => {
  if (!user) return false;
  return user.roles?.includes(role) ?? false;
};

export const hasAllRoles = (user: User | null, roles: ("author" | "explorer" | "creator" | "superadmin")[]): boolean => {
  if (!user) return false;
  return roles.every(role => user.roles?.includes(role));
};

export const hasAnyRole = (user: User | null, roles: ("author" | "explorer" | "creator" | "superadmin")[]): boolean => {
  if (!user) return false;
  return roles.some(role => user.roles?.includes(role));
};

interface AuthContextType {
  user: User | null;
  login: (email: string, password: string) => Promise<void>;
  register: (
    email: string,
    password: string,
    confirmPassword: string,
    username?: string,
    firstName?: string,
    lastName?: string,
    securityQuestion?: string,
    securityAnswer?: string,
    roles?: ("author" | "explorer" | "creator")[]
  ) => Promise<void>;
  logout: () => void;
  loading: boolean;
  requestPasswordReset: (email: string) => Promise<void>;
  confirmPasswordReset: (
    email: string,
    token: string,
    newPassword: string
  ) => Promise<void>;
  resendVerificationEmail: (email: string) => Promise<void>;
  addRole: (role: "author" | "explorer") => Promise<void>;
  removeRole: (role: "author" | "explorer") => Promise<void>;
  /**
   * KAN-216: merge a partial patch into the shared auth user so consumers
   * that mount later (e.g. Profile after a mode switch) read the updated
   * value instead of a stale one. switchMode uses this to publish
   * preferred_mode without a full reload or an extra GET /users/me.
   */
  updateUser: (patch: Partial<User>) => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider = ({ children }: { children: ReactNode }) => {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const checkUser = async () => {
      try {
        // Just try to get the user. If cookies are valid, it will succeed.
        const profile = await apiClient.get<User>("/users/me", { silent: true }); // ProtectedRoute shows progress
        setUser(profile);
      } catch (error) {
        // If 401, we are not logged in. That's fine.
        setUser(null);
      } finally {
        setLoading(false);
      }
    };
    checkUser();
    
    // Subscribe to token refreshes (optional now, but good for state sync)
    setOnTokenRefresh(async () => {
      try {
        const profile = await apiClient.get<User>("/users/me", { silent: true });
        setUser(profile);
      } catch {
        setUser(null);
      }
    });
  }, []);

  useEffect(() => {
    let isLoggingOut = false;
    const handleAuthExpired = () => {
      if (isLoggingOut) return;
      isLoggingOut = true;
      setUser(null);
      fetch(`${API_BASE_URL}/auth/logout`, { method: 'POST', credentials: 'include' })
        .catch(() => {})
        .finally(() => { isLoggingOut = false; });
    };
    window.addEventListener(AUTH_EXPIRED_EVENT, handleAuthExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, handleAuthExpired);
  }, []);

  // Redirect to onboarding if needed
  useEffect(() => {
    if (user && user.onboarding_completed === false && window.location.pathname !== "/onboarding" && window.location.pathname !== "/auth") {
         window.location.href = "/onboarding"; 
    }
  }, [user]);

  const login = async (email: string, password: string) => {
    // Suppress auth-expired events during login to prevent race condition:
    // login 200 → /users/me 401 (cookie not stored yet) → AUTH_EXPIRED → logout clears cookies
    setSuppressAuthExpired(true);
    try {
      // AuthPage's button shows progress for login and register.
      await apiClient.post("/auth/login", { email, password }, { silent: true });
      // After login, cookies are set. Fetch user profile.
      const profile = await apiClient.get<User>("/users/me", { silent: true });
      setUser(profile);
    } finally {
      setSuppressAuthExpired(false);
    }
  };

  const register = async (
    email: string,
    password: string,
    confirmPassword: string,
    username?: string,
    firstName?: string,
    lastName?: string,
    securityQuestion?: string,
    securityAnswer?: string,
    roles: ("author" | "explorer" | "creator")[] = ["creator"]
  ) => {
    await apiClient.post("/auth/register", {
      display_name: username,
      email,
      password,
      confirm_password: confirmPassword,
      first_name: firstName,
      last_name: lastName,
      security_question: securityQuestion,
      security_answer: securityAnswer,
      roles,
    }, { silent: true });
    // await login(email, password);
  };

  const addRole = async (role: "author" | "explorer") => {
    await apiClient.post("/users/me/roles", { role });
    const profile = await apiClient.get<User>("/users/me");
    setUser(profile);
  };

  const removeRole = async (role: "author" | "explorer") => {
    await apiClient.delete(`/users/me/roles/${role}`);
    const profile = await apiClient.get<User>("/users/me");
    setUser(profile);
  };

  const updateUser = (patch: Partial<User>) => {
    setUser((prev) => (prev ? { ...prev, ...patch } : prev));
  };

  const requestPasswordReset = async (email: string) => {
    await apiClient.post("/auth/request-password-reset", { email });
  };

  const confirmPasswordReset = async (
    email: string,
    token: string,
    newPassword: string
  ) => {
    await apiClient.post("/auth/confirm-password-reset", {
      email,
      token,
      new_password: newPassword,
    });
  };

  const resendVerificationEmail = async (email: string) => {
    await apiClient.post("/auth/resend-activation-link", { email });
  };

  const logout = async () => {
    try {
      await apiClient.post("/auth/logout", {});
    } catch (e) {
      // Ignore error on logout
    }
    setUser(null);
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        login,
        register,
        logout,
        loading,
        requestPasswordReset,
        confirmPasswordReset,
        resendVerificationEmail,
        addRole,
        removeRole,
        updateUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
};
