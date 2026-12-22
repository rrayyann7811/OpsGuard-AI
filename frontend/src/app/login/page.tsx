'use client';
import { useAccount } from '@/components/session';
import { redirect } from 'next/navigation';
export default function Login() {
  const user = useAccount();
  if (user) redirect('/');
  return null;
}
