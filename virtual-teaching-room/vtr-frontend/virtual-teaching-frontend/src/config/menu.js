export const appMenus = [
  {
    path: '/notices',
    label: '通知公告',
    public: true
  },
  {
    path: '/courseware',
    label: '教学中心',
    roles: ['STUDENT', 'TEACHER', 'ADMIN', 'SUPER_ADMIN']
  },
  {
    path: '/workbench',
    label: '教师工作台',
    roles: ['TEACHER', 'ADMIN', 'ADMINISTRATOR', 'SUPER_ADMIN']
  },
  {
    path: '/artifacts',
    label: 'AI 产物',
    roles: ['TEACHER', 'ADMIN', 'ADMINISTRATOR', 'SUPER_ADMIN']
  },
  {
    path: '/chat',
    label: '消息',
    roles: ['STUDENT', 'TEACHER', 'ADMIN', 'ADMINISTRATOR', 'SUPER_ADMIN']
  },
  {
    path: '/agent',
    label: '智能体',
    roles: ['STUDENT', 'TEACHER', 'ADMIN', 'ADMINISTRATOR', 'SUPER_ADMIN']
  },
  {
    path: '/activities',
    label: '教研活动',
    public: true
  },
  {
    path: '/forum',
    label: '教研社区',
    public: true
  },
  {
    path: '/notifications',
    label: '消息通知',
    roles: ['STUDENT', 'TEACHER', 'ADMIN', 'SUPER_ADMIN']
  },
  {
    path: '/admin',
    label: '管理中心',
    roles: ['ADMIN', 'ADMINISTRATOR', 'SUPER_ADMIN']
  }
]
