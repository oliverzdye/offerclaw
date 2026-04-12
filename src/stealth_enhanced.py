"""
增强版反检测模块 - 针对 BOSS直聘 强风控系统
包含：浏览器指纹伪装、人类行为模拟、风控监控
"""
import random
import time
import math
from typing import Optional, Tuple, List
from loguru import logger


STEALTH_SCRIPT_ENHANCED = """
(function() {
    'use strict';
    
    // ============ 1. 核心属性伪装 ============
    
    // 1.1 隐藏 webdriver（最关键）
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined,
        configurable: true,
        enumerable: true
    });
    
    // 1.2 删除自动化标识
    delete navigator.__proto__.webdriver;
    
    // 1.3 修复 navigator 属性
    const navigatorProps = {
        plugins: [
            { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
            { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai', description: '' },
            { name: 'Native Client', filename: 'internal-nacl-plugin', description: '' }
        ],
        languages: ['zh-CN', 'zh', 'en-US', 'en'],
        platform: 'MacIntel',
        vendor: 'Google Inc.',
        maxTouchPoints: 0,
        hardwareConcurrency: 8,
        deviceMemory: 8,
        cookieEnabled: true,
        doNotTrack: null,
        pdfViewerEnabled: true,
        javaEnabled: () => false,
        appCodeName: 'Mozilla',
        appName: 'Netscape',
        appVersion: navigator.userAgent,
        onLine: true,
        vendorSub: '',
        productSub: '20030107',
        product: 'Gecko'
    };
    
    for (const [key, value] of Object.entries(navigatorProps)) {
        try {
            Object.defineProperty(navigator, key, {
                get: () => value,
                configurable: true,
                enumerable: true
            });
        } catch (e) {}
    }
    
    // ============ 2. Chrome 对象伪装 ============
    
    window.chrome = {
        app: {
            isInstalled: false,
            InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' },
            RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' }
        },
        runtime: {
            OnInstalledReason: { CHROME_UPDATE: 'chrome_update', INSTALL: 'install', SHARED_MODULE_UPDATE: 'shared_module_update', UPDATE: 'update' },
            OnRestartRequiredReason: { APP_UPDATE: 'app_update', OS_UPDATE: 'os_update', PERIODIC: 'periodic' },
            PlatformArch: { ARM: 'arm', ARM64: 'arm64', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
            PlatformNaclArch: { ARM: 'arm', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
            PlatformOs: { ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac', OPENBSD: 'openbsd', WIN: 'win' },
            RequestUpdateCheckStatus: { NO_UPDATE: 'no_update', THROTTLED: 'throttled', UPDATE_AVAILABLE: 'update_available' },
            connect: function() { return { onDisconnect: { addListener: function() {} }, onMessage: { addListener: function() {} }, postMessage: function() {} }; },
            sendMessage: function() { return new Promise(() => {}); }
        },
        csi: function() { return { onloadT: Date.now(), pageT: Date.now() - performance.timing.navigationStart, startE: performance.timing.navigationStart, tran: 15 }; },
        loadTimes: function() {
            return {
                commitLoadTime: Date.now() / 1000 - 2,
                connectionInfo: 'http/1.1',
                finishDocumentLoadTime: Date.now() / 1000 - 0.5,
                finishLoadTime: Date.now() / 1000,
                firstPaintAfterLoadTime: 0,
                firstPaintTime: Date.now() / 1000 - 1.5,
                navigationType: 'Other',
                npnNegotiatedProtocol: 'unknown',
                requestTime: Date.now() / 1000 - 3,
                startLoadTime: Date.now() / 1000 - 2.5,
                wasAlternateProtocolAvailable: false,
                wasFetchedViaSpdy: false,
                wasNpnNegotiated: false
            };
        }
    };
    
    // ============ 3. 权限 API 伪装 ============
    
    const originalQuery = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = (parameters) => {
        const result = {
            state: 'granted',
            status: 'granted',
            onchange: null
        };
        
        const permissionMap = {
            'notifications': Notification.permission,
            'geolocation': 'prompt',
            'midi': 'prompt',
            'camera': 'prompt',
            'microphone': 'prompt',
            'clipboard-read': 'prompt',
            'clipboard-write': 'prompt',
            'payment-handler': 'prompt',
            'persistent-storage': 'prompt',
            'push': Notification.permission === 'granted' ? 'granted' : 'prompt'
        };
        
        if (parameters.name in permissionMap) {
            result.state = permissionMap[parameters.name];
        }
        
        return Promise.resolve(result);
    };
    
    // ============ 4. Canvas 指纹随机化 ============
    
    const canvasNoise = (() => {
        const seed = Math.random() * 0.0001;
        return () => seed * (Math.random() * 2 - 1);
    })();
    
    const originalGetContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(type, ...args) {
        const context = originalGetContext.call(this, type, ...args);
        
        if (type === '2d' && context) {
            const originalGetImageData = context.getImageData;
            const originalToDataURL = context.toDataURL;
            const originalToBlob = context.toBlob;
            
            context.getImageData = function(sx, sy, sw, sh) {
                const imageData = originalGetImageData.call(this, sx, sy, sw, sh);
                const data = imageData.data;
                for (let i = 0; i < data.length; i += 4) {
                    data[i] = Math.max(0, Math.min(255, data[i] + canvasNoise()));
                    data[i + 1] = Math.max(0, Math.min(255, data[i + 1] + canvasNoise()));
                    data[i + 2] = Math.max(0, Math.min(255, data[i + 2] + canvasNoise()));
                }
                return imageData;
            };
            
            context.toDataURL = function(...args) {
                try {
                    const result = originalToDataURL.apply(this, args);
                    // 添加微小噪声
                    return result;
                } catch (e) {
                    return 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
                }
            };
        }
        
        return context;
    };
    
    // ============ 5. WebGL 指纹伪装 ============
    
    const getParameterProxyHandler = {
        apply: function(target, thisArg, args) {
            const param = args[0];
            const gl = thisArg;
            
            // RENDERER
            if (param === 37446) {
                return 'ANGLE (Intel, Intel Iris OpenGL Engine, OpenGL 4.1)';
            }
            // VENDOR
            if (param === 37445) {
                return 'Google Inc. (Intel)';
            }
            // UNMASKED_VENDOR_WEBGL
            if (param === 0x9245) {
                return 'Google Inc. (Intel)';
            }
            // UNMASKED_RENDERER_WEBGL
            if (param === 0x9246) {
                return 'ANGLE (Intel, Intel Iris OpenGL Engine, OpenGL 4.1)';
            }
            
            return target.apply(thisArg, args);
        }
    };
    
    // WebGL1
    if (WebGLRenderingContext.prototype.getParameter) {
        WebGLRenderingContext.prototype.getParameter = new Proxy(
            WebGLRenderingContext.prototype.getParameter,
            getParameterProxyHandler
        );
    }
    
    // WebGL2
    if (WebGL2RenderingContext.prototype.getParameter) {
        WebGL2RenderingContext.prototype.getParameter = new Proxy(
            WebGL2RenderingContext.prototype.getParameter,
            getParameterProxyHandler
        );
    }
    
    // ============ 6. AudioContext 指纹 ============
    
    const originalAudioContext = window.AudioContext || window.webkitAudioContext;
    if (originalAudioContext) {
        const originalCreateAnalyser = originalAudioContext.prototype.createAnalyser;
        const originalCreateOscillator = originalAudioContext.prototype.createOscillator;
        
        originalAudioContext.prototype.createAnalyser = function(...args) {
            const analyser = originalCreateAnalyser.apply(this, args);
            const originalGetFloatFrequencyData = analyser.getFloatFrequencyData.bind(analyser);
            
            analyser.getFloatFrequencyData = function(array) {
                originalGetFloatFrequencyData(array);
                for (let i = 0; i < array.length; i++) {
                    array[i] += Math.random() * 0.0001 - 0.00005;
                }
            };
            
            return analyser;
        };
    }
    
    // ============ 7. 屏幕信息伪装 ============
    
    Object.defineProperties(screen, {
        availWidth: { get: () => screen.width, configurable: true },
        availHeight: { get: () => screen.height - 25, configurable: true },
        availTop: { get: () => 25, configurable: true },
        availLeft: { get: () => 0, configurable: true },
        colorDepth: { get: () => 24, configurable: true },
        pixelDepth: { get: () => 24, configurable: true },
        orientation: {
            get: () => ({
                type: 'landscape-primary',
                angle: 0,
                onchange: null
            }),
            configurable: true
        }
    });
    
    // ============ 8. 时区伪装 ============
    
    const originalDateTimeFormat = Intl.DateTimeFormat;
    Intl.DateTimeFormat = function(...args) {
        const instance = new originalDateTimeFormat(...args);
        const originalResolvedOptions = instance.resolvedOptions.bind(instance);
        instance.resolvedOptions = function() {
            const options = originalResolvedOptions();
            options.timeZone = 'Asia/Shanghai';
            return options;
        };
        return instance;
    };
    
    // ============ 9. iframe contentWindow 检测 ============
    
    const originalContentWindow = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'contentWindow');
    Object.defineProperty(HTMLIFrameElement.prototype, 'contentWindow', {
        get: function() {
            const window = originalContentWindow.get.call(this);
            if (window) {
                try {
                    Object.defineProperty(window.navigator, 'webdriver', {
                        get: () => undefined,
                        configurable: true
                    });
                } catch (e) {}
            }
            return window;
        }
    });
    
    // ============ 10. 自动化检测绕过 ============
    
    // 覆盖 $cdc_ 和 $wdc_ 变量
    const cdcProps = ['$cdc_asdjflasutopfhvcZLmcfl_', '$cdc_', '$wdc_', '__webdriver_evaluate', '__selenium_evaluate', '__webdriver_script_function', '__webdriver_script_func', '__webdriver_script_fn', '__fxdriver_evaluate', '__driver_unwrapped', '__webdriver_unwrapped', '__driver_evaluate', '__selenium_unwrapped', '__fxdriver_unwrapped'];
    
    cdcProps.forEach(prop => {
        try {
            delete window[prop];
            delete document[prop];
        } catch (e) {}
    });
    
    // ============ 11. Performance API ============
    
    const originalNow = performance.now.bind(performance);
    const timeOffset = Math.random() * 0.1;
    performance.now = function() {
        return originalNow() + timeOffset;
    };
    
    // ============ 12. 标记注入完成 ============
    
    window.__stealth_injected = Date.now();
    window.__stealth_version = '2.0';
    
    console.log('[Stealth] Enhanced anti-detection script injected');
})();
"""


class HumanBehaviorSimulator:
    """人类行为模拟器 - 模拟真实用户的鼠标轨迹、点击、滚动等行为"""
    
    def __init__(self, driver, config: dict = None):
        self.driver = driver
        self.config = config or {}
        self.anti_detect = self.config.get("anti_detect", {})
    
    def bezier_curve(self, start: Tuple[int, int], end: Tuple[int, int], 
                     control_points: int = 2) -> List[Tuple[int, int]]:
        """生成贝塞尔曲线鼠标轨迹"""
        points = [start]
        
        distance = math.sqrt((end[0] - start[0])**2 + (end[1] - start[1])**2)
        num_points = max(10, int(distance / 10))
        
        for i in range(1, num_points):
            t = i / num_points
            
            if control_points == 2:
                ctrl1 = (
                    start[0] + (end[0] - start[0]) * 0.25 + random.randint(-30, 30),
                    start[1] + (end[1] - start[1]) * 0.25 + random.randint(-30, 30)
                )
                ctrl2 = (
                    start[0] + (end[0] - start[0]) * 0.75 + random.randint(-30, 30),
                    start[1] + (end[1] - start[1]) * 0.75 + random.randint(-30, 30)
                )
                
                x = (1-t)**3 * start[0] + 3*(1-t)**2*t * ctrl1[0] + 3*(1-t)*t**2 * ctrl2[0] + t**3 * end[0]
                y = (1-t)**3 * start[1] + 3*(1-t)**2*t * ctrl1[1] + 3*(1-t)*t**2 * ctrl2[1] + t**3 * end[1]
            else:
                ctrl = (
                    start[0] + (end[0] - start[0]) * 0.5 + random.randint(-50, 50),
                    start[1] + (end[1] - start[1]) * 0.5 + random.randint(-50, 50)
                )
                x = (1-t)**2 * start[0] + 2*(1-t)*t * ctrl[0] + t**2 * end[0]
                y = (1-t)**2 * start[1] + 2*(1-t)*t * ctrl[1] + t**2 * end[1]
            
            points.append((int(x), int(y)))
        
        points.append(end)
        return points
    
    def human_move_to(self, element, from_pos: Tuple[int, int] = None):
        """人类风格的鼠标移动"""
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            from selenium.webdriver.common.by import By
            
            if not element:
                return
            
            actions = ActionChains(self.driver)
            
            rect = self.driver.execute_script("""
                const rect = arguments[0].getBoundingClientRect();
                return {
                    x: rect.x + rect.width / 2,
                    y: rect.y + rect.height / 2,
                    width: rect.width,
                    height: rect.height
                };
            """, element)
            
            if not rect:
                actions.move_to_element(element).perform()
                return
            
            target_x = int(rect['x']) + random.randint(-5, 5)
            target_y = int(rect['y']) + random.randint(-5, 5)
            
            if from_pos:
                start_x, start_y = from_pos
            else:
                start_x = random.randint(100, 500)
                start_y = random.randint(100, 500)
            
            trajectory = self.bezier_curve((start_x, start_y), (target_x, target_y))
            
            for i, (x, y) in enumerate(trajectory):
                actions.move_by_offset(x - start_x, y - start_y)
                start_x, start_y = x, y
                
                if i % 3 == 0:
                    time.sleep(random.uniform(0.001, 0.01))
            
            actions.perform()
            
        except Exception as e:
            logger.debug(f"Human move failed: {e}")
            try:
                ActionChains(self.driver).move_to_element(element).perform()
            except:
                pass
    
    def human_click(self, element):
        """人类风格的点击"""
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            
            self.human_move_to(element)
            
            time.sleep(random.uniform(0.05, 0.15))
            
            if random.random() < 0.1:
                time.sleep(random.uniform(0.1, 0.3))
            
            actions = ActionChains(self.driver)
            actions.click(element)
            actions.perform()
            
            time.sleep(random.uniform(0.05, 0.1))
            
        except Exception as e:
            logger.debug(f"Human click failed: {e}")
            try:
                element.click()
            except:
                pass
    
    def human_type(self, element, text: str):
        """人类风格的输入"""
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            
            self.human_move_to(element)
            element.click()
            time.sleep(random.uniform(0.1, 0.2))
            
            actions = ActionChains(self.driver)
            
            for i, char in enumerate(text):
                actions.send_keys(char)
                
                delay = random.uniform(0.05, 0.15)
                if char in ' \n':
                    delay *= 1.5
                if random.random() < 0.05:
                    delay += random.uniform(0.1, 0.3)
                
                time.sleep(delay)
            
            actions.perform()
            
        except Exception as e:
            logger.debug(f"Human type failed: {e}")
            try:
                element.send_keys(text)
            except:
                pass
    
    def human_scroll(self, distance: int = 300):
        """人类风格的滚动"""
        try:
            if distance == 0:
                return
            
            direction = 1 if distance > 0 else -1
            remaining = abs(distance)
            
            while remaining > 0:
                step = min(remaining, random.randint(50, 150))
                scroll_amount = step * direction
                
                self.driver.execute_script(f"window.scrollBy(0, {scroll_amount});")
                
                remaining -= step
                
                delay = random.uniform(0.02, 0.08)
                if random.random() < 0.1:
                    delay += random.uniform(0.1, 0.3)
                
                time.sleep(delay)
                
        except Exception as e:
            logger.debug(f"Human scroll failed: {e}")
            try:
                self.driver.execute_script(f"window.scrollBy(0, {distance});")
            except:
                pass
    
    def random_pause(self, min_seconds: float = 0.5, max_seconds: float = 2.0):
        """随机停顿"""
        time.sleep(random.uniform(min_seconds, max_seconds))
    
    def random_mouse_jitter(self):
        """随机鼠标抖动"""
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            
            actions = ActionChains(self.driver)
            
            for _ in range(random.randint(1, 3)):
                x = random.randint(-20, 20)
                y = random.randint(-20, 20)
                actions.move_by_offset(x, y)
                time.sleep(random.uniform(0.01, 0.05))
            
            actions.perform()
            
        except Exception as e:
            logger.debug(f"Mouse jitter failed: {e}")
    
    def simulate_reading(self, min_seconds: float = 2.0, max_seconds: float = 5.0):
        """模拟阅读行为"""
        duration = random.uniform(min_seconds, max_seconds)
        start_time = time.time()
        
        while time.time() - start_time < duration:
            action = random.choice(['scroll', 'jitter', 'pause'])
            
            if action == 'scroll':
                self.human_scroll(random.randint(-100, 100))
            elif action == 'jitter':
                self.random_mouse_jitter()
            else:
                self.random_pause(0.1, 0.3)


class RiskControlMonitor:
    """风控监控器 - 检测并应对风控措施"""
    
    def __init__(self, driver):
        self.driver = driver
        self.captcha_keywords = [
            '验证码', 'captcha', 'verify', '安全验证', '图形验证',
            '滑动验证', '点击验证', '人机验证', '安全检测'
        ]
        self.block_keywords = [
            '访问频繁', '操作过于频繁', '请稍后再试', '账号异常',
            '已被限制', '暂时无法访问', '请求过于频繁'
        ]
    
    def check_captcha(self) -> bool:
        """检测是否出现验证码"""
        try:
            page_source = self.driver.page_source.lower()
            page_text = self.driver.execute_script("return document.body.innerText;") or ""
            
            for keyword in self.captcha_keywords:
                if keyword.lower() in page_source or keyword in page_text:
                    logger.warning(f"检测到验证码关键词: {keyword}")
                    return True
            
            captcha_selectors = [
                'iframe[src*="captcha"]',
                '.captcha-container',
                '#captcha',
                '[class*="captcha"]',
                '[id*="captcha"]',
                '.verify-container',
                '.slide-verify',
                '.geetest'
            ]
            
            for selector in captcha_selectors:
                try:
                    elements = self.driver.find_elements("css selector", selector)
                    if elements and any(e.is_displayed() for e in elements):
                        logger.warning(f"检测到验证码元素: {selector}")
                        return True
                except:
                    pass
            
            return False
            
        except Exception as e:
            logger.debug(f"验证码检测失败: {e}")
            return False
    
    def check_blocked(self) -> bool:
        """检测是否被限制"""
        try:
            page_source = self.driver.page_source.lower()
            page_text = self.driver.execute_script("return document.body.innerText;") or ""
            
            for keyword in self.block_keywords:
                if keyword.lower() in page_source or keyword in page_text:
                    logger.warning(f"检测到限制关键词: {keyword}")
                    return True
            
            return False
            
        except Exception as e:
            logger.debug(f"限制检测失败: {e}")
            return False
    
    def check_login_required(self) -> bool:
        """检测是否需要登录"""
        try:
            page_source = self.driver.page_source.lower()
            current_url = self.driver.current_url.lower()
            
            login_indicators = [
                '请登录', '登录后继续', '立即登录',
                '/login', '/signin', '/auth'
            ]
            
            for indicator in login_indicators:
                if indicator.lower() in page_source or indicator in current_url:
                    return True
            
            return False
            
        except Exception as e:
            logger.debug(f"登录检测失败: {e}")
            return False
    
    def get_risk_level(self) -> str:
        """获取当前风险等级"""
        if self.check_blocked():
            return 'blocked'
        if self.check_captcha():
            return 'captcha'
        if self.check_login_required():
            return 'login_required'
        return 'normal'
    
    def wait_for_captcha_resolution(self, timeout: int = 60) -> bool:
        """等待验证码解决"""
        logger.info("等待用户解决验证码...")
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            if not self.check_captcha():
                logger.info("验证码已解决")
                return True
            time.sleep(2)
        
        logger.warning("验证码解决超时")
        return False
