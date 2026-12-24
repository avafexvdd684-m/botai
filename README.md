# GitHub + Render দিয়ে ২৪/৭ Telegram Bot হোস্ট করার নিয়ম

> **সতর্কতা:** GitHub-এ কখনোই আপনার আসল `BOT_TOKEN` কোডের ভেতর লিখে আপলোড করবেন না! `BOT_TOKEN` সবসময় Render-এর **Environment Variables**-এ বসাবেন।

## ধাপ ১: GitHub-এ ফাইল আপলোড করুন
একটি নতুন **Private** GitHub Repository তৈরি করুন এবং নিচের ফাইলগুলো আপলোড করুন:
- `bot.py`
- `requirements.txt`
- `render.yaml`

## ধাপ ২: Render-এ Deploy করুন
1. [render.com](https://render.com) এ লগইন করুন (GitHub দিয়ে লগইন করা সহজ)।
2. **New +** → **Web Service** সিলেক্ট করুন এবং আপনার GitHub Repo কানেক্ট করুন।
   *(অথবা **Blueprint** সিলেক্ট করলে `render.yaml` থেকেই সব অটো সেট হবে!)*
3. নিচের সেটিংস দিন:
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python bot.py`
   - **Instance Type:** `Free`
4. **Environment Variables** অংশে নিচের ভ্যারিয়েবলগুলো যোগ করুন:
   - `BOT_TOKEN` = `@BotFather` থেকে পাওয়া আপনার আসল টোকেন
   - `ADMIN_USERNAME` = `xyzort`
   - `DB_PATH` = `personal_bot.db`
5. **Deploy Web Service** বাটনে ক্লিক করুন।

*(আমাদের `bot.py`-এ বিল্ট-ইন হেলথ-চেক সার্ভার দেওয়া আছে, তাই Render নিজেই `$PORT` ও `/health` পেয়ে সফলভাবে Deploy করবে!)*

## ধাপ ৩: Render Free প্ল্যানে ২৪/৭ জেগে রাখুন (Sleep বন্ধ করুন)
Render Free Web Service ১৫ মিনিট কোনো ভিজিট না পেলে স্লিপ হয়ে যায়। এটি ২৪ ঘণ্টা চালু রাখতে:
1. Render deploy শেষে যে URL পাবেন (যেমন `https://your-bot.onrender.com`), সেটি কপি করুন।
2. [uptimerobot.com](https://uptimerobot.com)-এ ফ্রি অ্যাকাউন্ট খুলে একটি **HTTP(s) Monitor** তৈরি করুন:
   - **URL:** `https://your-bot.onrender.com/health`
   - **Monitoring Interval:** `5 minutes`
এতে বট আর স্লিপ হবে না—২৪/৭ অন থাকবে!

## ধাপ ৪: প্রথমবার চালু করে Access Key নিন
1. Render-এর **Logs** ট্যাবে গেলে প্রথম **Access Key** দেখতে পাবেন।
2. Telegram-এ আপনার বটে `@xyzort` অ্যাকাউন্ট থেকে `/start` দিলেই আপনি অ্যাডমিন হিসেবে লগইন হবেন ও আপনার আসল User ID লক হয়ে যাবে।

## গুরুত্বপূর্ণ নোট (SQLite ডাটাবেস সেফটি)
Render Free প্ল্যানে সার্ভার রিস্টার্ট/রিডিপ্লয় হলে লোকাল ফাইল (`personal_bot.db`) রিসেট হয়ে যায়। তাই:
- **ফ্রি প্ল্যানে:** অ্যাডমিন প্যানেল থেকে নিয়মিত **💾 ডাটাবেস ব্যাকআপ (.db)** ডাউনলোড করে রাখুন।
- **স্থায়ীভাবে সেভ রাখতে (Paid Plan):** Render-এ **Persistent Disk** যোগ করে মাউন্ট পাথ `/var/data` দিন এবং `DB_PATH=/var/data/personal_bot.db` সেট করুন।
