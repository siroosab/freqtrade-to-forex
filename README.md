# Forex Trading Platform

یک پلتفرم مستقل برای اجرای استراتژی‌های معامله‌گری فارکس، دریافت داده‌های بازار،
بک‌تست، مدیریت ریسک و اتصال به حساب OANDA Practice است. رابط کاربری از طریق API
داخلی پروژه ارائه می‌شود و اطلاعات حساب از صفحه تنظیمات سرور وارد می‌شود.

## امکانات اصلی

- اجرای API و رابط کاربری در یک سرویس
- اتصال به OANDA Practice برای دریافت داده و اجرای معاملات آزمایشی
- بک‌تست و تحلیل عملکرد استراتژی‌ها
- مدیریت موقعیت، حد ریسک و هزینه‌های معامله
- اجرای استراتژی نمونه EMA Cross
- حالت Paper برای آزمایش بدون ارسال سفارش واقعی

## نصب روی Ubuntu

دستورهای زیر را روی سرور Ubuntu و از پوشه پروژه اجرا کنید.

### 1. نصب پیش‌نیازها

اسکریپت نصب به `sudo`، `git`، ابزارهای کامپایل و یکی از نسخه‌های Python
3.11 تا 3.14 نیاز دارد. اگر Python روی سرور نصب نیست، نسخهٔ پیش‌فرض Ubuntu را
همراه با venv و فایل‌های توسعه نصب کنید. برای ساخت رابط کاربری نیز Node.js
20.19+ یا 22.12+ و npm لازم است. این روش روی نسخه‌های جدید Ubuntu که Python
3.11 را ارائه نمی‌کنند نیز کار می‌کند.

```bash
sudo apt update
sudo apt install -y git curl build-essential python3 python3-venv python3-dev nodejs npm
```

نسخه Python را بررسی کنید:

```bash
python3 --version
```

### 2. دریافت پروژه

این مخزن خصوصی است، بنابراین دریافت پروژه روی سرور باید با یک **Deploy Key فقط خواندنی** انجام شود.

#### مرحله ۱: ساخت کلید روی سرور

روی همان سروری که برنامه روی آن اجرا می‌شود وارد شوید و دستورهای زیر را اجرا کنید:

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -C "freqtrade-to-forex-update" -f ~/.ssh/freqtrade_to_forex_deploy
chmod 600 ~/.ssh/freqtrade_to_forex_deploy
cat ~/.ssh/freqtrade_to_forex_deploy.pub
```

کلید عمومیِ نمایش‌داده‌شده را کپی کنید.

#### مرحله ۲: اضافه کردن کلید در GitHub

1. وارد مخزن خصوصی GitHub شوید.
2. به `Settings` بروید.
3. روی `Deploy keys` کلیک کنید.
4. روی `Add deploy key` کلیک کنید.
5. کلید عمومی کپی‌شده را در بخش `Key` قرار دهید.
6. گزینه `Allow write access` را انتخاب نکنید، چون کلید فقط خواندنی است.
7. روی `Add key` کلیک کنید.

#### مرحله ۳: تنظیم کلید روی سرور و دریافت پروژه

فایل SSH را باز کنید:

```bash
nano ~/.ssh/config
```

این تنظیمات را اضافه کنید:

```sshconfig
Host github.com-freqtrade-to-forex
    HostName github.com
    User git
    IdentityFile ~/.ssh/freqtrade_to_forex_deploy
    IdentitiesOnly yes
    StrictHostKeyChecking accept-new
```

سپس پروژه را clone کنید:

```bash
cd ~
git clone git@github.com-freqtrade-to-forex:siroosab/freqtrade-to-forex.git forex_bot
cd ~/forex_bot
git switch stable
git remote set-url origin git@github.com-freqtrade-to-forex:siroosab/freqtrade-to-forex.git
```

دسترسی را تست کنید:

```bash
ssh -T git@github.com-freqtrade-to-forex
```

اگر GitHub پاسخ `successfully authenticated` را نشان داد، تنظیم Deploy Key درست است.

### 3. نصب اولیه یا نصب ناموفق قبلی

این دستورها را وقتی استفاده کنید که پروژه تازه روی سرور clone شده است، یا نصب
قبلی قبل از ساخته‌شدن کامل `.venv` متوقف شده است:

```bash
cd ~/forex_bot
git pull --ff-only origin stable
chmod +x setup.sh
./setup.sh --install-forex
```

این دستورها محیط مجازی `.venv` را می‌سازند، وابستگی‌های لازم را نصب می‌کنند،
رابط کاربری را می‌سازند و فایل تنظیمات اولیه را در `user_data/config.json`
ایجاد می‌کنند. در این مرحله
حساب‌های اولیهٔ رابط نیز در همین فایل تنظیم می‌شوند؛ رمزهای ازقبل‌تنظیم‌شده
بازنویسی نمی‌شوند. این مسیر را برای به‌روزرسانی روزمره استفاده نکنید، چون
`.venv` را دوباره می‌سازد.

### 4. فعال‌کردن محیط Python

```bash
source .venv/bin/activate
```

برای اطمینان از نصب:

```bash
python --version
python -c "import freqtrade; print('Forex platform is ready')"
```

### 5. اجرای API

```bash
python -m uvicorn freqtrade.forex.api:app --host 127.0.0.1 --port 8090
```

این API build production رابط React را نیز از همان پورت سرو می‌کند؛ بنابراین
برای استفاده معمول روی VPS نیازی به اجرای جداگانه Vite یا پورت `5173` نیست.
برای دسترسی از اینترنت، API را پشت reverse proxy با TLS/HTTPS قرار دهید و
پورت `8090` را مستقیماً در اینترنت منتشر نکنید. دامنه را به سرور متصل کنید و
TLS را فعال کنید؛ برنامه باید scheme اصلی HTTPS را از proxy دریافت کند.
احراز هویت عمومی روی HTTP مسدود است. استفاده از IP عمومی با HTTP، مانند
`http://<server-ip>:8090`، پشتیبانی نمی‌شود؛ کوکی ورود `Secure` است و مرورگر
آن را در HTTP نمی‌پذیرد.

## آپدیت کردن پروژه از داخل سایت

در سایت فقط حساب `admin` می‌تواند بررسی update و انجام update را ببیند و اجرا کند.

### کارهای لازم روی GitHub

برای اولین بار فقط این کار را یک‌بار انجام دهید:

1. به مخزن خصوصی در GitHub بروید.
2. `Settings` را باز کنید.
3. روی `Deploy keys` کلیک کنید.
4. کلید عمومی سرور را اضافه کنید.
5. گزینه `Allow write access` را خاموش بگذارید.

برای ساخت کلید و clone پروژه، بخش قبلی همین README را مرحله‌به‌مرحله دنبال کنید.
کلید خصوصی فقط روی سرور باقی می‌ماند و در سایت یا GitHub قرار نمی‌گیرد.

### کارهای لازم روی سرور

1. وارد پوشه پروژه شوید:

```bash
cd ~/forex_bot
```

2. مطمئن شوید روی branch پایدار هستید:

```bash
git switch stable
git branch --show-current
```

خروجی باید `stable` باشد.

3. مطمئن شوید آدرس مخزن از نوع SSH است:

```bash
git remote set-url origin git@github.com-freqtrade-to-forex:siroosab/freqtrade-to-forex.git
git remote -v
```

4. دسترسی SSH را تست کنید:

```bash
ssh -T git@github.com-freqtrade-to-forex
```

5. نصب اولیه را با این دستور انجام دهید:

```bash
chmod +x setup.sh
./setup.sh --install-forex
```

این دستور `.venv` و رابط سایت را می‌سازد. برای updateهای بعدی نباید این دستور را دوباره اجرا کنید؛
به‌جای آن از دکمه‌های داخل سایت استفاده کنید.

6. سرویس یا API را اجرا کنید. اگر از systemd استفاده می‌کنید، restart را بعد از هر update داخل
قسمت `Linux systemd service` در صفحه Setup انجام دهید.

### آپدیت روزانه از داخل سایت

1. با حساب `admin` وارد سایت شوید.
2. به صفحه `Setup` بروید.
3. روی `Software update` پیدا کنید.
4. روی `Check for updates` کلیک کنید.
5. اگر به‌روزرسانی موجود بود، روی `Apply update` کلیک کنید.
6. بعد از پایان update، روی `Restart service` در بخش `Linux systemd service` کلیک کنید.

فرایند سایت خودکار این کارها را انجام می‌دهد:

- دریافت آخرین commit از GitHub
- بررسی تغییرات local سرور
- دانلود نسخه جدید
- update کردن وابستگی‌های Python
- ساخت دوباره رابط React
- ذخیره نسخه قبلی برای امکان rollback

پوشه‌های `user_data` و فایل‌های تنظیمات شما حذف نمی‌شوند.

### اگر سایت گفته تغییرات local وجود دارد

قبل از آپدیت، تغییرات local را بررسی کنید:

```bash
cd ~/forex_bot
git status --short
```

#### اگر فقط این خط را می‌بینید

```text
D apps/ui/package-lock.json
```

فقط فایل package-lock را بدون حذف فایل‌های دیگر به وضعیت Git برگردانید:

```bash
git restore --source=HEAD -- apps/ui/package-lock.json
git status --short
```

بعد از restore، دوباره در سایت روی `Check for updates` کلیک کنید.
همچنین سایت نسخه جدید‌تر آن را دکمه `Restore package-lock.json only` نمایش می‌دهد
که همان فرمان بالا را فقط روی این فایل اجرا می‌کند.

اگر تغییرات دیگری هم وجود دارند، آن‌ها را نباید با `git clean` یا `git reset --hard`
حذف کنید، مگر اینکه مطمئن باشید تغییرات ناخواسته هستند. تغییرات مفید را با Git commit کنید،
یا فقط فایل‌های اضافی مشخص‌شده را بازیابی کنید. پوشه `user_data` معمولاً در Git دیده نمی‌شود
و نباید برای رفع local changes پاک شود.

### دکمه Rollback

بعد از هر update، دکمه `Rollback last update` نسخه قبلی را برمی‌گرداند و دوباره
وابستگی‌های Python و React را می‌سازد.

بعد از rollback نیز باید سرویس را restart کنید تا نسخه قبلی وارد حافظه API شود.

### خطاهای رایج

**خطای SSH یا Deploy Key:** دسترسی کلید را از سرور تست کنید:

```bash
ssh -T git@github.com-freqtrade-to-forex
chmod 600 ~/.ssh/freqtrade_to_forex_deploy
ls -la ~/.ssh
```

مطمئن شوید کلید Deploy در همان مخزن اضافه شده باشد و گزینه `Allow write access` خاموش باشد.

**خطای local changes:** خروجی `git status --short` را ببینید و تغییرات ناخواسته را مدیریت کنید.

**خطای Node یا npm:** روی سرور Node.js را بررسی کنید:

```bash
node --version
npm --version
```

نسخه Node باید حداقل `20.19` یا `22.12` باشد.

**خطای .venv:** اگر محیط مجازی وجود ندارد، ابتدا نصب اولیه را یک بار دیگر انجام دهید:

```bash
cd ~/forex_bot
./setup.sh --install-forex
```

**Docker:** این امکان برای checkout مستقیم Git روی سرور است. اگر پروژه داخل Docker اجرا می‌شود،
به‌جای update Git داخل UI، image را rebuild یا pull کنید و container را restart کنید.

### ارسال ایمیل با Gmail SMTP

این راهنما ارسال اعلان‌های ایمیلی از سرور Ubuntu با استفاده از Gmail SMTP و
Python را توضیح می‌دهد.

#### ۱. فعال‌کردن تأیید دومرحله‌ای

وارد تنظیمات امنیتی حساب Google شوید و **2-Step Verification** را فعال کنید:

https://myaccount.google.com/security

#### ۲. ساخت App Password

از صفحه زیر یک App Password بسازید و نامی مثل `Ubuntu Bot` برای آن انتخاب
کنید:

https://myaccount.google.com/apppasswords

Google یک رمز ۱۶ کاراکتری نمایش می‌دهد. آن را همان زمان در یک password manager
مطمئن ذخیره کنید؛ App Password را در مخزن، اسکرین‌شات یا پیام عمومی قرار ندهید.
برای ایجاد App Password، تأیید دومرحله‌ای باید فعال باشد.

#### ۳. پیکربندی اعلان‌ها در پنل

با حساب admin وارد `/login` شوید و در صفحهٔ `/setup`، بخش **GMAIL SMTP →
Email delivery settings**
این موارد را وارد کنید:

- **Recipient email**: آدرسی که اعلان‌ها باید به آن ارسال شوند.
- **Gmail account**: همان آدرس Gmail که App Password برای آن ساخته شده است.
- **Gmail App Password**: رمز ۱۶ کاراکتری مرحلهٔ قبل. فاصله‌های بین گروه‌های
  رمز هنگام ارسال حذف می‌شوند.
- رویدادهایی که می‌خواهید اعلان آن‌ها را دریافت کنید.

روی **Test Gmail SMTP** بزنید تا یک ایمیل واقعی آزمایشی ارسال شود؛ سپس تنظیمات
را ذخیره و اعلان‌ها را فعال کنید. رمز در سرور ذخیره می‌شود و دوباره در رابط
نمایش داده نمی‌شود. ارتباط با `smtp.gmail.com:587` و رمزنگاری STARTTLS انجام
می‌شود. برای حذف App Password ذخیره‌شده، **Remove saved App Password and
disable email** را انتخاب کنید.

فایل تنظیمات ایمیل به‌صورت پیش‌فرض در
`user_data/oanda/email-notifications.json` ذخیره می‌شود. در صورت نیاز می‌توانید
مسیر آن را با متغیر محیطی `EMAIL_NOTIFICATION_SETTINGS_PATH` تغییر دهید. فایل
را در Git commit یا در اختیار دیگران قرار ندهید.

وقتی Email delivery فعال است، همین **Recipient email** برای کد تأیید ورود و
بازیابی گذرواژه استفاده می‌شود. ورود از IP جدید با تاریخ و زمان Europe/London
هشدار ایمیلی می‌فرستد؛ اولین IP فقط به‌عنوان مبنا ثبت می‌شود. پس از ۷ روز،
ورود بعدی به کد یک‌بارمصرف ایمیلی نیاز دارد. اگر ارسال کد در آن مرحله شکست
بخورد، ورود مسدود می‌ماند تا ارسال ایمیل درست شود. کدها پس از ۱۰ دقیقه منقضی
می‌شوند. تغییر گذرواژه از بخش **Account security** در `/setup` و بازیابی آن از
پیوند **Forgot password?** در `/login` در دسترس است. تغییر/بازیابی گذرواژه
نشست‌های قبلی را باطل می‌کند.

### احراز هویت رابط و API

نصب اولیهٔ پروژه این دو حساب را در `user_data/config.json` اضافه می‌کند؛ اگر
حسابی با همین نام ازقبل وجود داشته باشد، مقادیر سفارشی آن حفظ می‌شود:

| نام کاربری | گذرواژهٔ اولیه | نقش |
|---|---|---|
| `admin` | `1234` | `admin` |
| `operator` | `abcd` | `operator` |

برای محیط امن/پیش‌فرض، `FOREX_API_USERS_JSON` همچنان بهتر است و گذرواژه‌ها باید
حداقل ۱۲ نویسه داشته باشند. برای تنظیم محلی بر اساس درخواست شما، در
`user_data/config.json` می‌توانید این قالب را استفاده کنید و حداقل طول گذرواژه
۴ نویسهٔ عددی/حرفی مجاز است:

```json
{
  "api_users": {
    "admin": {
      "password": "1234",
      "role": "admin"
    },
    "operator": {
      "password": "abcd",
      "role": "operator"
    }
  }
}
```

مقدار JSON را در secret manager یا فایل محیطی خارج از مخزن نگه دارید و آن را
commit نکنید، به‌ویژه در تنظیمات production. گذرواژه‌های اولیهٔ بالا ضعیف‌اند؛
پس از اولین ورود از بخش **Account security** آن‌ها را به گذرواژه‌ای با حداقل
۱۲ نویسه تغییر دهید. نقش‌های مجاز `viewer`، `operator` و `admin` هستند. نشست
در کوکی `HttpOnly`, `SameSite=Lax` و در محیط غیرمحلی `Secure` نگه‌داری می‌شود،
تا ۷ روز اعتبار دارد و بین صفحه‌ها/تب‌های مرورگر مشترک است. عملیات تغییردهنده
علاوه بر نقش به نشست معتبر و CSRF همان نشست نیاز دارند.

پس از ورود به `/login`، در صورت نیاز به راه‌اندازی اولیه به صفحه `/setup`
هدایت می‌شوید. اطلاعات OANDA فقط پس از ورود ارسال و ذخیره می‌شوند. برای استفاده
از راه‌اندازی اولیه، حساب operator یا admin لازم است.

حالا در مرورگر باز کنید:

```text
https://YOUR_DOMAIN/login
```

دامنه باید به reverse proxy دارای TLS اشاره کند؛ ورود عمومی با HTTP پشتیبانی
نمی‌شود. برای IP واقعی کاربر پشت proxy، فقط CIDRهای proxy مورد اعتماد را در
`FOREX_TRUSTED_PROXIES` تنظیم کنید. در `/setup`، محیط Practice یا
Live و token همان محیط را انتخاب کنید. دکمه کشف حساب فقط درخواست‌های GET
می‌فرستد؛ برای Live فقط CFD با کد `003` و Spread Betting با کد `002` قابل
انتخاب‌اند. در Practice اگر OANDA tag نوع حساب را برنگرداند، حساب فقط وقتی با
عنوان `Practice / V20` نمایش داده می‌شود که summary و فهرست instrumentها قابل
خواندن باشند. حساب‌های دیگر قابل انتخاب نیستند.

Live setup فقط با نشست admin و پس از تأیید جداگانهٔ حساب در صفحه انجام می‌شود.
این تأیید روی سرور ثبت می‌شود؛ متغیر `OANDA_LIVE_CONFIRM` لازم نیست و فایل
config بارگذاری‌شده نمی‌تواند به‌تنهایی مجوز Live ایجاد کند. ذخیرهٔ هر حسابی
اجرای خودکار قبلی را متوقف می‌کند تا تغییر محیط یا credentials اجرای قبلی را
زنده نگه ندارد.

### 5.1. اجرای خودکار سیگنال‌های تأییدشده

پس از تأیید strategy و timeframe هر جفت‌ارز در Review، در `/setup` گزینهٔ
**Start automatic strategy execution immediately after saving** را انتخاب کنید؛
یا اجرای خودکار را از پنل **Trading overview** در Dashboard فعال کنید. این worker کندل‌های تکمیل‌شده
را می‌خواند، سیگنال‌های long و short strategy تأییدشده را ارزیابی می‌کند و
سفارش Market را از مسیر OANDA ثبت می‌کند. وضعیت اجرا و نتیجهٔ هر چرخه در همان
پنل نمایش داده می‌شود؛ فعال‌سازی Live علاوه بر تأیید Live در Setup به دسترسی
admin و تأیید صریح شروع ترید نیاز دارد.
بعد از ذخیرهٔ Setup صفحه باز می‌ماند و نتیجهٔ ذخیره و فعال‌شدن اجرا را نشان
می‌دهد؛ وضعیت فعال، زمان آخرین چرخه و خطای احتمالی چرخه نیز در همان صفحه تازه
می‌شود.

پیش از فعال‌سازی، در **Risk controls → Pre-trade** برای هر جفت‌ارز سمت مجاز،
حداکثر تعداد Units، بودجهٔ ریسک و حداکثر exposure را تنظیم کنید؛ در بخش
**After order controls** نیز stop loss را تعیین کنید. تنظیم پیش‌فرض سمت `NONE`
است؛ این حالت اجازهٔ ورود جدید نمی‌دهد. برای ورود در هر دو جهت، سمت را به
`BOTH` تغییر دهید. داشبورد مقادیر `unitsAvailable` LONG و SHORT را مستقیماً از
قیمت OANDA نمایش می‌دهد تا اپراتور بتواند سقف Units را آگاهانه انتخاب کند.
مقدار نمایش‌داده‌شده لحظه‌ای و تضمین‌شده نیست و ممکن است پیش از ارسال تغییر کند.

حجم خودکار با بودجهٔ ریسک محاسبه می‌شود و از هیچ‌یک از این محدودیت‌ها عبور
نمی‌کند: سقف Units تنظیم‌شده، حداکثر exposure، `unitsAvailable` بروکر و حجم
قابل‌مشاهده در **Depth of Market**. OANDA در پاسخ fill یا cancel نهایی است؛ اگر
قیمت، مشخصات ابزار، عمق بازار، stop loss یا اطلاعات لازم در دسترس نباشد،
سفارش ارسال نمی‌شود. تنظیمات Risk بین restartهای سرور در
`user_data/oanda/risk-config.json` نگهداری می‌شوند.

اهرم را نمی‌توان به‌عنوان پارامتر مستقل هر سفارش OANDA تنظیم کرد؛ مارجین و
`marginRate` بر اساس حساب و ابزار معاملاتی توسط OANDA تعیین می‌شوند. داشبورد
نرخ مارجین و مارجین آزاد گزارش‌شده از بروکر را نشان می‌دهد و ظرفیت قابل‌معاملهٔ
بروکر نیز در سقف Units موجود منعکس می‌شود. ورودی دستی اهرم عمداً برای جلوگیری
از نمایش کنترلی که روی سفارش اثر ندارد حذف شده است.

معاملهٔ خودکار باز با سیگنال خروج strategy، سیگنال ورود مخالف یا ROI تأییدشده
بسته می‌شود؛ اگر Take Profit روی سفارش فعال باشد، خروج را خود OANDA انجام می‌دهد.
در حالت معکوس‌کردن، سفارش جدید فقط پس از تأیید fill سفارش بستن ارسال می‌شود.
معاملهٔ دستی باز روی همان جفت‌ارز مانع ورود خودکار می‌شود و توسط این worker
مدیریت یا بسته نمی‌شود. خاموش‌کردن کنترل اجرای خودکار جلوی چرخه‌های بعدی را
می‌گیرد؛ برای تأیید اجرای واقعی در محیط عملیاتی، نتیجهٔ Fill/Cancel را در
Dashboard و تاریخچهٔ معاملات OANDA بررسی کنید. تست‌های پروژه با client آزمایشی
انجام می‌شوند و سفارش Live ارسال نمی‌کنند.

### 5.2. رفتار صحیح سفارش‌های Market و علت لغو توسط OANDA

در OANDA، پاسخ HTTP 200 از `POST /v3/accounts/{account}/orders` به‌تنهایی
به معنای Filled شدن سفارش نیست. برای حالت Market Order باید پاسخ کامل
بروکر بررسی شود و به‌ویژه فیلدهای `orderFillTransaction` و
`orderCancelTransaction.reason` در نظر گرفته شوند.

- اگر `orderFillTransaction` وجود داشته باشد، سفارش واقعی اجرا شده است و
  فیلد `fillPrice` باید استفاده شود.
- اگر `orderCancelTransaction` وجود داشته باشد، سفارش توسط OANDA لغو شده و
  علت دقیق در `orderCancelTransaction.reason` آمده است؛ مثلاً
  `INSUFFICIENT_MARGIN`, `CLIENT_REQUEST`, `MARKET_HALTED` و غیره.
- عبارت سادهٔ `Order Cancelled` به‌تنهایی کافی نیست، چون علت واقعی باید در
  UI و API نمایش داده شود.

در این پروژه، نتیجهٔ سفارش API باید این شکل باشد:

```json
{
  "status": "cancelled",
  "orderId": "12345",
  "transactionId": "67890",
  "fillPrice": null,
  "reason": "INSUFFICIENT_MARGIN",
  "cancelReason": "INSUFFICIENT_MARGIN"
}
```

این نکته برای تست‌های Practice و Live مهم است: نباید سفارش فقط به خاطر اینکه
HTTP 200 برگشته است، به‌عنوان Filled فرض شود؛ باید وضعیت نهایی broker
مشاهده و در داشبورد نشان داده شود.

### 5.3. رفع خطای 404 فایل‌های UI بعد از به‌روزرسانی

اگر بعد از `git pull` یا به‌روزرسانی پروژه، صفحه `/setup` باز می‌شود اما
فایل‌های JavaScript و CSS داخل `/assets/...` با خطای `404 Not Found`
برمی‌گردند، مشکل معمولاً مربوط به build قدیمی رابط کاربری است. این اتفاق
زمانی رخ می‌دهد که فایل‌های Vite جدید تولید نشده‌اند و `index.html` به نام
حافظه‌دار قدیمی اشاره می‌کند.

در این حالت، پروژه را از شاخه `stable` بگیرید، محیط مجازی را فعال کنید، UI را
بازسازی کنید و سپس سرور را دوباره راه‌اندازی کنید:

```bash
cd ~/forex_bot
git fetch --all
git checkout stable
git pull --ff-only origin stable

source .venv/bin/activate

npm --prefix apps/ui install
npm --prefix apps/ui run build

pkill -f "uvicorn freqtrade.forex.api:app" || true
python -m uvicorn freqtrade.forex.api:app --host 127.0.0.1 --port 8090
```

اگر فقط از ترمینال می‌خواهید اجرا کنید، همین دستور آخر بدون systemd کافی است.
در این حالت نباید `/assets/index-*.js` 404 بدهد و رابط کاربری باید بدون خطای
asset باز شود. اگر هنوز 404 مشاهده کردید، حتماً `Ctrl + F5` یا refresh کامل
مرورگر را انجام دهید و مطمئن شوید یک نسخهٔ قبلی از uvicorn هنوز در حال اجرا
نیست.

## به‌روزرسانی نصب موجود

### 6. به‌روزرسانی نصب سالم

اگر نصب قبلی کامل است و فقط می‌خواهید تغییرات جدید پروژه را دریافت کنید، از
پوشه پروژه و در حالی که محیط مجازی فعال نیست، فقط این دستورها را اجرا کنید:

```bash
cd ~/forex_bot
./setup.sh --update-forex
```

این دستور کد جدید را از شاخه `stable` دریافت می‌کند، وابستگی‌های Python را
به‌روز می‌کند و نصب editable پروژه را refresh می‌کند. محیط `.venv` و فایل
`user_data/config.json` حذف یا دوباره‌سازی نمی‌شوند.

قبل از به‌روزرسانی، تغییرات محلی را commit یا stash کنید. پس از پایان update،
اگر API با `systemd` اجرا می‌شود آن را restart کنید:

```bash
systemctl --user restart freqtrade-forex
systemctl --user status freqtrade-forex
```

## اجرای سرویس در پس‌زمینه

برای اجرای دائمی روی Ubuntu می‌توانید از `systemd` استفاده کنید. نصب پروژه
در این راهنما داخل `~/forex_bot` انجام شده است و فایل `freqtrade.service` نیز
همین مسیر را استفاده می‌کند. این فرمان‌ها را یک‌بار از ترمینال کاربر سرور اجرا
کنید تا unit نصب و فعال شود:

```bash
mkdir -p ~/.config/systemd/user
cp ~/forex_bot/freqtrade.service ~/.config/systemd/user/freqtrade-forex.service
systemctl --user daemon-reload
systemctl --user enable --now freqtrade-forex
systemctl --user status freqtrade-forex
```

بعد از نصب unit، مدیر سیستم می‌تواند از بخش **Linux systemd service** در
صفحهٔ `/setup` وضعیت سرویس، آخرین ۸۰ خط لاگ، و عملیات start، stop، restart،
daemon-reload و enable/disable را مدیریت کند. این کنترل‌ها فقط برای نقش admin
و روی Linux فعال‌اند؛ فرمان‌ها به سرویس ثابت `freqtrade-forex` محدود هستند.
اگر unit نصب نشده باشد، راه‌اندازی اولیه همچنان باید از ترمینال انجام شود.

مشاهده لاگ‌ها:

```bash
journalctl --user -u freqtrade-forex -f
```

این فرمان فقط لاگ‌ها را می‌خواند و سرویس را start یا restart نمی‌کند. اگر UI
باز نمی‌شود، اول وضعیت خود unit و پاسخ API محلی را بررسی کنید:

```bash
systemctl --user status freqtrade-forex --no-pager
systemctl --user show freqtrade-forex -p MainPID -p ActiveState -p ControlGroup
pgrep -af 'uvicorn freqtrade.forex.api:app'
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' --max-time 10 http://127.0.0.1:8090/
```

اگر `ActiveState=inactive` و `MainPID=0` است ولی `curl` پاسخ می‌گیرد، API از
یک اجرای دیگر (مثلاً Uvicorn اجراشده در نشست SSH) سرو می‌شود، نه از این unit.
به‌خصوص اگر پردازهٔ Uvicorn به `bash`/نشست SSH تعلق دارد، آن را اجرای systemd
فرض نکنید. پیش از متوقف‌کردن آن، وضعیت اجرای زنده و Hyperopt را بررسی کنید؛
توقف API می‌تواند workerهای داخل همان فرایند را نیز متوقف کند. اجرای دستی را
فقط از همان ترمینالی که شروع شده، پس از اطمینان از امن‌بودن توقف، با `Ctrl+C`
تمام کنید؛ سپس unit را start کنید:

```bash
systemctl --user start freqtrade-forex
systemctl --user status freqtrade-forex --no-pager
```

`Restart=on-failure` در unit، توقف عادی با `SIGTERM` یا دستور `systemctl stop`
را restart نمی‌کند؛ این رفتار عمدی است. برای بررسی خطاهای سرویس، لاگ را جداگانه
در ترمینال دیگری دنبال کنید.

برای اجرای سرویس بعد از logout و reboot، یک‌بار lingering را فعال کنید:

```bash
sudo loginctl enable-linger "$USER"
```

## تنظیمات و امنیت

  reverse proxy مانند Nginx و HTTPS استفاده کنید.

```text
https://YOUR_DOMAIN/health
```

## CLI دانلود داده، Hyperopt و بک‌تست

فرمان‌های زیر از endpointهای فقط‌خواندنی OANDA برای دریافت داده استفاده
می‌کنند. اعتبارنامه را در `user_data/config.json` یا متغیرهای محیطی
`OANDA_TOKEN` و `OANDA_ACCOUNT_ID` تنظیم کنید. در Windows، همین فرمان‌ها را
داخل PowerShell فعال‌شده با `.venv` اجرا کنید.

```bash
# دانلود مستقل؛ داده در کش محلی ذخیره می‌شود
python -m freqtrade.forex download-data --pair EUR/USD --timeframe 1h --count 5000

# Hyperopt استراتژی در 5m با کمتر از 30 روز بازار فارکس
python -m freqtrade.forex hyperopt --pair EUR/USD --timeframe 5m --count 5000 --epochs 30 --strategy ForexEmaStrategy

# بک‌تست همان بازهٔ محدود
python -m freqtrade.forex backtest --pair EUR/USD --timeframe 5m --count 5000 --strategy ForexEmaStrategy

# اجبار به دانلود تازه هنگام بک‌تست یا پاک‌کردن کش
python -m freqtrade.forex backtest --pair EUR/USD --timeframe 5m --count 5000 --strategy ForexEmaStrategy --refresh-data
python -m freqtrade.forex cache-clear --pair EUR/USD --timeframe 1h

# مشاهدهٔ strategy، timeframe و وضعیت تأیید جفت‌ارزها
python -m freqtrade.forex show-timeframes

# مشاهدهٔ تنظیمات و وضعیت تأیید یک جفت‌ارز مشخص
python -m freqtrade.forex show-timeframes --pair EUR/USD
```

در Hyperopt استراتژی‌های Freqtrade، جدول `minimal_roi` نیز با سه پلهٔ زمانی و
سه پلهٔ سود، متناسب با تایم‌فریم و نوسان میانهٔ True Range در کندل‌های بخش
آموزش جست‌وجو می‌شود. نوسان برای مقایسه به بازده معمول 5m نرمال می‌شود:
نوسان کمتر دامنهٔ زمان نگهداری را بلندتر و هدف سود را کوچک‌تر می‌کند؛ نوسان بیشتر
دامنهٔ زمان را کوتاه‌تر و هدف سود را متناسباً بزرگ‌تر می‌کند. هدف‌ها بر اساس
حرکت موردانتظار در افق هر پله تعیین می‌شوند، محدود می‌مانند و با دقت اعشاری
مناسب برای فارکس نمونه‌گیری می‌شوند. دادهٔ اعتبارسنجی در برآورد نوسان وارد
نمی‌شود. گزارش Hyperopt مقدار نوسان معمول 5m و طبقهٔ کم/متوسط/زیاد آن را نیز
نمایش می‌دهد. بهترین جدول در گزارش با نام
`best_minimal_roi` ذخیره می‌شود. پارامترهای بهینه‌سازی‌پذیر فضای `sell`/`exit`
نیز همراه پارامترهای ورود جست‌وجو می‌شوند؛ برای نمونه، پارامترهای خروجی که
سیگنال‌های خروج را کنترل می‌کنند در candidateها اعمال می‌شوند. در بک‌تست، خروج
بر اساس ROI مستقل از سیگنال خروج انجام می‌شود. candidateهای بدون معامله در بخش
اعتبارسنجی پایین‌تر از candidateهای دارای معامله رتبه می‌گیرند.
در Hyperopt وب، جدول ROI و پارامترهای سازندهٔ آن در گزارش و نتیجهٔ منتظر تأیید
ذخیره می‌شوند؛ پس از تأیید، همراه همان جفت‌ارز، strategy و تایم‌فریم ثبت و در
سیگنال‌ها و بک‌تست بعدی اعمال می‌شوند. Hyperopt زمان‌بندی‌شده
نیز از همین مسیر استفاده می‌کند؛ گزارش تأییدنشده به‌تنهایی تنظیم زنده را عوض نمی‌کند.
در `02 · Manual Hyperopt` گزینهٔ `Include ROI in optimization` در دسترس است.
سیگنال‌های خروج و خروج در اثر معکوس‌شدن سیگنال، در Hyperopt، بک‌تست
`Research · 01` و اجرای زنده فقط بر اساس `use_exit_signal` تعریف‌شده در خود
strategy فعال یا غیرفعال می‌شوند؛ مقدار آن در تنظیمات Hyperopt یا revision
تأییدشده override نمی‌شود. خاموش‌کردن ROI فقط خروج ROI را غیرفعال می‌کند.
Hyperopt زمان‌بندی‌شده نیز از تنظیم strategy انتخاب‌شده پیروی می‌کند.
در همین پنل، دکمهٔ `🏆 Auto Objective` همهٔ Objectiveهای فهرست‌شده را به‌ترتیب،
با تنظیمات یکسانِ ثبت‌شده هنگام شروع اجرا می‌کند. پیشرفت Objective جاری نمایش
داده می‌شود؛ دکمهٔ توقف، اجرای جاری و ادامهٔ دنباله را متوقف می‌کند. اگر یک
Objective با خطا پایان یابد، دنباله متوقف می‌شود و خطا نمایش داده می‌شود.
در بخش `02 · Manual Hyperopt` صفحهٔ `/hyperopt`، گزینهٔ `Trailing stop loss`
تعیین می‌کند که trailing در ارزیابی candidateها شبیه‌سازی شود و وضعیت آن همراه
نتیجهٔ همان جفت‌ارز، strategy و تایم‌فریم ذخیره شود. هر سفارش زنده از ابتدا با
حدضرر ثابت ثبت می‌شود؛ اگر trailing در revision تأییدشده روشن باشد، worker هر
۱۵ ثانیه سود قیمت قابل‌بستن را بررسی می‌کند (bid برای long و ask برای short،
بنابراین spread در این محاسبه لحاظ می‌شود). trailing وقتی فعال می‌شود که سود
قیمت دست‌کم به حداقل فاصلهٔ مجاز OANDA برای نماد به‌علاوهٔ `Open-trade trailing
profit buffer` در پنل account-wide `Portfolio risk cockpit` برسد؛ مقدار آن
برای همهٔ جفت‌ارزها مشترک و به‌طور پیش‌فرض ۳ پیپ است. در این مدت حدضرر ثابت روی
OANDA باقی می‌ماند. فاصلهٔ
حدضرر متحرک با metadata نماد به دقت مجاز گرد می‌شود و محدودیت حداقل/حداکثر همان
نماد را رعایت می‌کند؛ فاصله همچنین طوری محدود می‌شود که قیمت توقف اسمی حداقل
به‌اندازهٔ حاشیهٔ انتخاب‌شده داخل سود بماند. این محاسبه سود نهایی را در برابر
گپ قیمت، لغزش یا هزینه‌های تأمین مالی تضمین نمی‌کند. پس از فعال‌شدن، ستون
`Stop` در `Broker positions` قیمت فعلی حدضرر متحرک دریافتی از OANDA را نشان
می‌دهد و با تازه‌سازی پوزیشن‌ها به‌روز می‌شود. وقتی trailing خاموش است،
حدضرر ثابت باقی می‌ماند.
در Hyperopt، حداقل فاصلهٔ stop خودکار دست‌کم یک pip و بزرگ‌تر از spread و
slippage محاسبه‌شده است تا حدضرر از هزینهٔ اجرای مدل‌شده کوچک‌تر نباشد.
پنل `Research · 01` در Backtest نیز برای revision تأییدشدهٔ همان جفت‌ارز،
strategy و تایم‌فریم دقیقاً از وضعیت trailing و فاصلهٔ ذخیره‌شده در Hyperopt
پیروی می‌کند؛ تنظیم فاصلهٔ دستی Backtest فقط وقتی trailing در revision خاموش
باشد اعمال می‌شود.

در پنل Scope صفحهٔ `/hyperopt` می‌توان تاریخچهٔ پژوهش را برحسب تعداد کندل یا روز
انتخاب کرد، موجودی کش را برای جفت‌ارز و تایم‌فریم انتخاب‌شده دید، بازهٔ تاریخ
شروع/پایان را دانلود کرد و کش همان جفت‌ارز/تایم‌فریم را پاک کرد. بازهٔ واردشده
برای دانلود شامل هر دو روز شروع و پایان است؛ محدودهٔ واقعی کندل‌های ذخیره‌شده نیز
با زمان UTC نمایش داده می‌شود.


`ForexEmaStrategy` جهت 4h را با EMA سریع/کند و شیب EMA سریع می‌سنجد؛ در اجرای
زنده، آخرین کندل در حال تشکیل 4h نیز در این جهت‌سنجی وارد می‌شود. ورود 5m فقط
پس از بازپس‌گیری EMA سریع و تأیید RSI، و هم‌جهت با روند 4h مجاز است. پارامترهای
EMAهای هر دو تایم‌فریم، RSI و حداقل ADX روند 4h در Hyperopt قابل تنظیم‌اند؛
حداقل ADX صفر فیلتر روند را غیرفعال می‌کند. نتیجهٔ 30 روز صرفاً غربال اولیه
است؛ پیش از استفادهٔ عملی، آن را روی بازه‌های
جداگانه و جفت‌ارزهای دیگر نیز ارزیابی کنید.

زیر‌فرمان‌های `show-timeframes` تنظیمات محلی را بدون اتصال به OANDA نمایش
می‌دهند. پیش از اجرای `dry-run`، مطمئن شوید strategy و timeframe هر جفت‌ارز با
نسخهٔ تأییدشده در Review مطابقت دارند.



در بک‌تست و Hyperopt، حدضرر و حدسود با OHLC کندل‌های موجود شبیه‌سازی می‌شوند؛
این شبیه‌سازی tick-level نیست و اگر هر دو سطح در یک کندل لمس شوند، حدضرر
محافظه‌کارانه زودتر فرض می‌شود. برای trailing stop نیز سطح تازه‌شده از حرکت
مساعد کندل برای کندل بعدی نگه داشته می‌شود تا ترتیب درون‌کندلی قیمت حدس زده نشود.

خلاصهٔ جدول‌مانند بک‌تست شامل تعداد معاملات، wins/draws/losses، win rate،
سود خالص و میانگین هر معامله به ارز حساب، gross profit/loss، profit factor،
حداکثر drawdown، هزینه‌ها و متوسط مدت معامله است؛ JSON کامل معاملات و منحنی
equity همچنان پس از جدول چاپ می‌شود.

## اجرای تست‌ها

با فعال‌بودن محیط مجازی:

```bash
python -m pytest tests/forex tests/test_ui_backend_contract.py -q
```

## مستندات تکمیلی

- [راهنمای نصب Forex](docs/forex_setup.md)
- [راهنمای اجرای OANDA Practice](docs/oanda_practice.md)
- [برنامه توسعه پروژه](docs/forex_project_plan.md)
- [تاریخچه تغییرات Forex](docs/forex_changelog.md)

## هشدار ریسک

این نرم‌افزار برای آزمایش و توسعه ساخته شده است. ابتدا با حساب Practice و
حالت Paper کار کنید. معامله‌گری با سرمایه واقعی ریسک مالی دارد و مسئولیت
تصمیم‌ها و نتایج استفاده از نرم‌افزار بر عهده کاربر است.