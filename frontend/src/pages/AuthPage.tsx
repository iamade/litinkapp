import React, { useState, useEffect } from "react";
import { useNavigate, useSearchParams, Link } from "react-router-dom";
import { useAuth } from "../contexts/AuthContext";
import { Mail, Lock, Eye, EyeOff } from "lucide-react";
import { toast } from "react-hot-toast";
import PasswordReset from "../components/PasswordReset";
import { apiClient, API_BASE_URL } from "../lib/api";
import { getPostAuthRedirect } from "../lib/explorerMode";

// Helper for Google Icon
const GoogleIcon = () => (
  <svg className="w-5 h-5" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
    <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" fill="#4285F4" />
    <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853" />
    <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" fill="#FBBC05" />
    <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335" />
  </svg>
);

// Helper for Apple Icon
const AppleIcon = () => (
  <svg className="w-5 h-5" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg">
    <path d="M17.05 20.28c-.98.95-2.05.8-3.08.35-1.09-.46-2.09-.48-3.24 0-1.44.62-2.2.44-3.06-.35C2.79 15.25 3.51 7.59 9.05 7.31c1.35.07 2.29.74 3.08.74 1.18 0 2.45-1.15 3.66-1.18 2.37.1 3.26 1.74 3.3.83 1.05.34 2.29 1.51 2.87-1.1-.64-2.82-.12-3.13 1.13-.53 2.14 1.15 4.98 3.51 5.38C19.78 17.5 18.5 19.46 17.05 20.28zm-2.82-14.7c.62-1.28 1.15-2.69.07-4.13-1.25.13-2.69.91-3.32 2.25-.61 1.25-1.12 2.75.12 4.07 1.22-.1 2.62-.97 3.13-2.19z" />
  </svg>
);

export default function AuthPage() {
  const [searchParams] = useSearchParams();
  const [isLogin, setIsLogin] = useState(searchParams.get('mode') !== 'register');
  const [showPasswordReset, setShowPasswordReset] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [confirmPassword, setConfirmPassword] = useState("");
  const [agreedToTerms, setAgreedToTerms] = useState(false);
  const { login, register, resendVerificationEmail } = useAuth();
  const navigate = useNavigate();
  const oauthError = searchParams.get('oauth_error');
  const accountUnavailableEmail = searchParams.get('email');

  // Sync form state with URL params supplied by OAuth redirects.
  useEffect(() => {
    setIsLogin(searchParams.get('mode') !== 'register');
    const queryEmail = searchParams.get('email');
    if (queryEmail !== null) {
      setEmail(queryEmail);
    }
  }, [searchParams]);

  useEffect(() => {
    if (oauthError === 'account_unavailable') {
      toast.error(
        "We couldn't sign in with that Google account. Please choose an active account or use email and password.",
        { id: 'oauth-account-unavailable' }
      );
    }
    if (oauthError === 'invalid_state') {
      toast.error(
        "Your sign-in session expired or is invalid. Please try signing in again.",
        { id: 'oauth-invalid-state' }
      );
    }
  }, [oauthError]);



  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);

    try {
      if (isLogin) {
        await login(email, password);
      } else {
        if (!agreedToTerms) {
          toast.error("You must agree to the Terms of Service and Privacy Policy.");
          setLoading(false);
          return;
        }
        if (password !== confirmPassword) {
          toast.error("Passwords do not match.");
          setLoading(false);
          return;
        }
        if (password.length < 6) {
          toast.error("Password must be at least 6 characters long.");
          setLoading(false);
          return;
        }
        await register(email, password, confirmPassword);
        toast.success(
          "Account created successfully! Please check your email for verification."
        );
        setIsLogin(true);
        setPassword("");
        setConfirmPassword("");
        setLoading(false);
        return;
      }
      
      try {
        const user = await apiClient.get<any>("/users/me", { silent: true });
        if (user.onboarding_completed === false) {
            navigate('/onboarding');
            return;
        }

        navigate(getPostAuthRedirect(user));
      } catch (err) {
         console.error("Failed to fetch user profile for redirect", err);
         navigate(getPostAuthRedirect({}));
      }
    } catch (error) {
      if (error instanceof Error) {
        toast.error(error.message);
      } else {
        toast.error("An unknown error occurred.");
      }
    } finally {
      setLoading(false);
    }
  };

  const handleResendVerification = async () => {
    if (!email) {
      toast.error("Please enter your email address first.");
      return;
    }

    try {
      await resendVerificationEmail(email);
      toast.success("Verification email sent! Check your inbox.");
    } catch (error) {
      if (error instanceof Error) {
        toast.error(error.message);
      } else {
        toast.error("Failed to send verification email.");
      }
    }
  };

  if (showPasswordReset) {
    return <PasswordReset onBack={() => setShowPasswordReset(false)} />;
  }

  return (
    <div className="min-h-screen flex flex-col bg-gray-50 dark:bg-[#0F0F23] text-gray-900 dark:text-white overflow-hidden relative transition-colors duration-300">
      {/* Background Elements */}
      <div className="absolute top-0 left-0 w-full h-full overflow-hidden pointer-events-none">
         <div className="absolute top-[-10%] left-[-10%] w-[40%] h-[40%] bg-purple-600/10 dark:bg-purple-600/20 blur-[120px] rounded-full"></div>
         <div className="absolute bottom-[-10%] right-[-10%] w-[40%] h-[40%] bg-blue-600/10 dark:bg-blue-600/10 blur-[120px] rounded-full"></div>
      </div>

      {/* Main Content */}
      <div className="flex-1 flex items-center justify-center p-4 relative z-10 pt-24">
        <div className="w-full max-w-md">
            {/* Glass Card */}
            <div className="bg-white/70 dark:bg-[#13132B]/80 backdrop-blur-xl border border-gray-200 dark:border-white/5 rounded-3xl p-8 shadow-2xl transition-all duration-300">
                
                <div className="text-center mb-10">
                    <h1 className="text-3xl font-bold mb-3 bg-gradient-to-r from-gray-900 to-gray-600 dark:from-white dark:to-gray-400 bg-clip-text text-transparent">
                        {isLogin ? "Welcome Back!" : "Start Creating AI Videos"}
                    </h1>
                    <p className="text-gray-600 dark:text-gray-400 text-sm">
                        {isLogin 
                          ? "Access your projects, track your video history, and continue where you left off." 
                          : "Turn your script or prompt into stunning videos instantly. Sign up for free today."}
                    </p>
                </div>

                {oauthError === 'invalid_state' && (
                    <div
                        role="alert"
                        className="mb-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-100"
                    >
                        Your sign-in session expired. Please try signing in with Google again.
                    </div>
                )}

                {oauthError === 'account_unavailable' && (
                    <div
                        role="alert"
                        className="mb-6 rounded-xl border border-purple-200 bg-purple-50 px-4 py-3 text-sm text-purple-900 dark:border-purple-500/30 dark:bg-purple-500/10 dark:text-purple-100"
                    >
                        <p className="font-semibold">Register to use that Google email with LitInkAI.</p>
                        <p className="mt-1">
                            We couldn't find an existing account{accountUnavailableEmail ? ` for ${accountUnavailableEmail}` : ""}.
                            Create one below with email and password, then you can sign in with Google next time.
                        </p>
                    </div>
                )}

                <form className="space-y-5" onSubmit={handleSubmit}>
                    
                    <div>
                        <label className="block text-xs font-semibold text-gray-500 dark:text-gray-400 mb-1.5 ml-1">Email</label>
                        <div className="relative">
                            <input
                                type="email"
                                required
                                value={email}
                                onChange={(e) => setEmail(e.target.value)}
                                placeholder="Enter email"
                                className="w-full bg-white dark:bg-[#0A0A1B] border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-white rounded-xl px-4 py-3 text-sm focus:outline-none focus:border-purple-500 focus:ring-1 focus:ring-purple-500 transition-all placeholder-gray-400 dark:placeholder-gray-600 pl-10"
                            />
                            <Mail className="w-4 h-4 text-gray-400 dark:text-gray-500 absolute left-3 top-3.5" />
                        </div>
                    </div>

                    <div>
                        <div className="flex justify-between items-center mb-1.5 ml-1">
                            <label className="block text-xs font-semibold text-gray-500 dark:text-gray-400">Password</label>
                            {isLogin && (
                                <button type="button" onClick={() => setShowPasswordReset(true)} className="text-xs text-purple-600 dark:text-purple-400 hover:text-purple-500 dark:hover:text-purple-300 transition-colors">
                                    Forgot Password?
                                </button>
                            )}
                        </div>
                        <div className="relative">
                            <input
                                type={showPassword ? "text" : "password"}
                                required
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                placeholder="Enter password"
                                className="w-full bg-white dark:bg-[#0A0A1B] border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-white rounded-xl px-4 py-3 text-sm focus:outline-none focus:border-purple-500 focus:ring-1 focus:ring-purple-500 transition-all placeholder-gray-400 dark:placeholder-gray-600 pl-10 pr-10"
                            />
                            <Lock className="w-4 h-4 text-gray-400 dark:text-gray-500 absolute left-3 top-3.5" />
                            <button
                              type="button"
                              onClick={() => setShowPassword(!showPassword)}
                              className="absolute right-3 top-3.5 text-gray-400 dark:text-gray-500 hover:text-gray-600 dark:hover:text-gray-300"
                            >
                              {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                            </button>
                        </div>
                    </div>

                    {!isLogin && (
                        <div>
                            <label className="block text-xs font-semibold text-gray-500 dark:text-gray-400 mb-1.5 ml-1">Confirm Password</label>
                            <div className="relative">
                                <input
                                    type={showConfirmPassword ? "text" : "password"}
                                    required
                                    value={confirmPassword}
                                    onChange={(e) => setConfirmPassword(e.target.value)}
                                    placeholder="Retype password"
                                    className="w-full bg-white dark:bg-[#0A0A1B] border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-white rounded-xl px-4 py-3 text-sm focus:outline-none focus:border-purple-500 focus:ring-1 focus:ring-purple-500 transition-all placeholder-gray-400 dark:placeholder-gray-600 pl-10 pr-10"
                                />
                                <Lock className="w-4 h-4 text-gray-400 dark:text-gray-500 absolute left-3 top-3.5" />
                                    <button
                                    type="button"
                                    onClick={() => setShowConfirmPassword(!showConfirmPassword)}
                                    className="absolute right-3 top-3.5 text-gray-400 dark:text-gray-500 hover:text-gray-600 dark:hover:text-gray-300"
                                >
                                    {showConfirmPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                                </button>
                            </div>
                        </div>
                    )}

                    {/* Terms & Privacy Checkbox - Registration Only */}
                    {!isLogin && (
                        <div className="flex items-start gap-3 mt-2">
                            <input
                                type="checkbox"
                                id="agree-terms"
                                checked={agreedToTerms}
                                onChange={(e) => setAgreedToTerms(e.target.checked)}
                                className="mt-0.5 w-4 h-4 rounded border-gray-300 dark:border-gray-600 text-purple-600 focus:ring-purple-500 bg-white dark:bg-[#0A0A1B] cursor-pointer"
                            />
                            <label htmlFor="agree-terms" className="text-xs text-gray-500 dark:text-gray-400 cursor-pointer leading-relaxed">
                                I agree to the{" "}
                                <Link to="/terms" target="_blank" className="text-purple-600 dark:text-purple-400 hover:underline">
                                    Terms of Service
                                </Link>{" "}
                                and{" "}
                                <Link to="/privacy" target="_blank" className="text-purple-600 dark:text-purple-400 hover:underline">
                                    Privacy Policy
                                </Link>
                            </label>
                        </div>
                    )}


                    <button
                        type="submit"
                        disabled={loading}
                        className="w-full py-3.5 bg-[#635BFF] hover:bg-[#5B36F5] text-white rounded-xl font-bold tracking-wide shadow-lg shadow-purple-900/30 transition-all transform hover:scale-[1.02] disabled:opacity-50 disabled:cursor-not-allowed mt-4"
                    >
                        {loading ? "Processing..." : (isLogin ? "Login" : "Register")}
                    </button>

                    {/* KAN-386: Social login — Google OAuth */}
                    <div className="relative my-6">
                        <div className="absolute inset-0 flex items-center">
                            <div className="w-full border-t border-gray-200 dark:border-gray-700"></div>
                        </div>
                        <div className="relative flex justify-center text-xs">
                            <span className="px-2 bg-white dark:bg-[#13132B] text-gray-500 dark:text-gray-400">or {isLogin ? "Login" : "Register"} with:</span>
                        </div>
                    </div>

                    <div className="flex justify-center gap-4">
                        <button 
                            type="button" 
                            onClick={() => window.location.href = `${API_BASE_URL}/auth/login/google`}
                            className="p-3 bg-gray-50 dark:bg-[#1A1A2E] border border-gray-200 dark:border-gray-700 rounded-full hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
                            aria-label="Login with Google"
                        >
                            <GoogleIcon />
                        </button>
                    </div>

                    <div className="text-center mt-6">
                         <button
                            type="button"
                            onClick={() => {
                                setIsLogin(!isLogin);
                                setPassword("");
                                setConfirmPassword("");
                                setAgreedToTerms(false);
                            }}
                            className="text-sm text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white transition-colors"
                         >
                            {isLogin 
                             ? <span>Don't have an account? <span className="text-[#635BFF]">Register</span></span>
                             : <span>Already have an account? <span className="text-[#635BFF]">Login</span></span>}
                         </button>
                    </div>
                </form>
            </div>

            <div className="mt-8 text-center">
                 <button
                    onClick={handleResendVerification}
                    className="text-xs text-gray-500 hover:text-purple-600 dark:hover:text-purple-400 transition-colors"
                  >
                    Didn't receive verification email?
                 </button>
            </div>
        </div>
      </div>
    </div>
  );
}
